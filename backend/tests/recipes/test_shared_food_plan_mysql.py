from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime
from threading import Barrier
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.enums import FoodType, MealType, MembershipStatus, UserRole
from app.models.domain import (
    Family,
    Food,
    FoodPlanItem,
    MealLog,
    Membership,
    SearchDocument,
    SearchIndexJob,
    User,
)
from app.schemas.foods import UpdateFoodRequest
from app.services import food_plan_completion
from app.services.food_plan_completion import CompleteFoodPlanItemCommand, complete_food_plan_item
from app.services.food_plan_locking import FoodPlanConflict
from app.services.food_plan_writes import (
    FoodPlanCreateSpec,
    FoodPlanUpdateSpec,
    create_plan_items,
    update_plan_item,
)
from app.services.food_writes import update_food
from app.services.search.jobs import process_search_index_job
from tests.model_usage.test_migration_mysql import MySqlAlembicDatabase, require_model_usage_mysql_url


pytestmark = pytest.mark.mysql


@pytest.fixture()
def shared_plan_database():
    database = MySqlAlembicDatabase.from_test_url(require_model_usage_mysql_url())
    database.recreate()
    try:
        database.upgrade("c5d6e7f8a9b0")
        engine = database.engine
        metadata = sa.MetaData()
        users_table = sa.Table("users", metadata, autoload_with=engine)
        memberships_table = sa.Table("memberships", metadata, autoload_with=engine)
        foods_table = sa.Table("foods", metadata, autoload_with=engine)
        sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
        with sessions() as db:
            db.add(Family(id="shared-family", name="共享家庭"))
            now = datetime.now(UTC)
            db.flush()
            for actor_id in ("creator", "member"):
                legacy_user_values = {
                    "id": actor_id,
                    "username": actor_id,
                    "display_name": actor_id,
                    "avatar_seed": "",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                }
                db.execute(
                    users_table.insert().values(
                        **{key: value for key, value in legacy_user_values.items() if key in users_table.c}
                    )
                )
            db.flush()
            for actor_id in ("creator", "member"):
                legacy_membership_values = {
                    "id": f"membership-{actor_id}",
                    "family_id": "shared-family",
                    "user_id": actor_id,
                    "role": UserRole.MEMBER.value,
                    "status": MembershipStatus.ACTIVE.value,
                    "created_at": now,
                    "updated_at": now,
                }
                db.execute(
                    memberships_table.insert().values(
                        **{
                            key: value
                            for key, value in legacy_membership_values.items()
                            if key in memberships_table.c
                        }
                    )
                )
            # Seed against the reflected c5d6e7f8a9b0 schema rather than HEAD ORM models
            # so later table columns (e.g. M2-01, M2-05A) do not break historical-revision seeding.
            legacy_food_values = {
                "id": "shared-food",
                "family_id": "shared-family",
                "name": "牛奶",
                "type": FoodType.INSTANT.value,
                "category": "未分类",
                "flavor_tags": [],
                "scene_tags": [],
                "suitable_meal_types": [],
                "source_name": "",
                "purchase_source": "",
                "scene": "",
                "notes": "",
                "routine_note": "",
                "stock_unit": "",
                "storage_location": "",
                "favorite": False,
                "row_version": 1,
                "created_at": now,
                "updated_at": now,
            }
            db.execute(
                foods_table.insert().values(
                    **{key: value for key, value in legacy_food_values.items() if key in foods_table.c}
                )
            )
            db.flush()
            db.add(FoodPlanItem(
                id="shared-plan", family_id="shared-family", user_id="creator", food_id="shared-food",
                plan_date=date(2099, 5, 20), meal_type=MealType.DINNER,
                note="历史家庭安排", status="planned", created_by="creator", updated_by="creator",
            ))
            db.commit()
        yield database, sessions, engine
    finally:
        if "engine" in locals():
            engine.dispose()
        database.dispose()


def test_shared_plan_migration_preserves_legacy_data_and_creator_deletion(shared_plan_database) -> None:
    database, sessions, engine = shared_plan_database
    database.upgrade("d6e7f8a9b0c1")
    database.upgrade("d6e7f8a9b0c1")
    assert database.current_revision() == "d6e7f8a9b0c1"
    creator_column = next(column for column in inspect(engine).get_columns("food_plan_items") if column["name"] == "user_id")
    assert creator_column["nullable"]
    creator_fk = next(fk for fk in inspect(engine).get_foreign_keys("food_plan_items") if fk["constrained_columns"] == ["user_id"])
    assert creator_fk["options"]["ondelete"] == "SET NULL"
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM users WHERE id = 'creator'"))
    with sessions() as db:
        item = db.get(FoodPlanItem, "shared-plan")
        assert item is not None
        assert item.user_id is None
        assert item.created_by == "creator"
        assert item.note == "历史家庭安排"
    with pytest.raises(RuntimeError, match="no creator"):
        database.downgrade("c5d6e7f8a9b0")
    assert database.current_revision() == "d6e7f8a9b0c1"


def test_shared_plan_migration_round_trip_keeps_existing_plan(shared_plan_database) -> None:
    database, sessions, engine = shared_plan_database
    database.upgrade("d6e7f8a9b0c1")
    database.downgrade("c5d6e7f8a9b0")
    creator_column = next(column for column in inspect(engine).get_columns("food_plan_items") if column["name"] == "user_id")
    assert not creator_column["nullable"]
    with sessions() as db:
        assert db.get(FoodPlanItem, "shared-plan").user_id == "creator"
    database.upgrade("d6e7f8a9b0c1")


def test_two_family_members_completing_one_plan_never_create_two_meals(shared_plan_database) -> None:
    database, sessions, _ = shared_plan_database
    database.upgrade("head")
    with sessions() as db:
        plan_row_version = db.get(FoodPlanItem, "shared-plan").row_version
    command = CompleteFoodPlanItemCommand(
        family_id="shared-family", actor_user_id="creator", item_id="shared-plan",
        expected_food_plan_item_row_version=plan_row_version,
    )
    barrier = Barrier(2, timeout=15)
    original_discover = food_plan_completion._load_plan_item_unlocked

    def synchronized_discover(db: Session, **kwargs):
        item = original_discover(db, **kwargs)
        barrier.wait()
        return item

    def complete_as(actor_id: str) -> str:
        with sessions() as db:
            try:
                result = complete_food_plan_item(db, replace(command, actor_user_id=actor_id))
                db.commit()
                return result["id"]
            except FoodPlanConflict as exc:
                db.rollback()
                assert exc.code == "food_plan_item_already_completed"
                assert exc.meal_log_id is not None
                return exc.meal_log_id

    with patch.object(food_plan_completion, "_load_plan_item_unlocked", side_effect=synchronized_discover):
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(complete_as, actor_id) for actor_id in ("creator", "member")]
            meal_ids = [future.result(timeout=25) for future in futures]

    assert len(set(meal_ids)) == 1
    with sessions() as db:
        assert db.scalar(select(func.count(MealLog.id))) == 1
        assert db.get(FoodPlanItem, "shared-plan").meal_log_id == meal_ids[0]
        assert complete_food_plan_item(db, replace(command, actor_user_id="member"))["id"] == meal_ids[0]


def test_concurrent_create_same_slot_enforces_open_001_even_with_open_read_view(shared_plan_database) -> None:
    database, sessions, _ = shared_plan_database
    database.upgrade("head")
    target_date = date(2099, 6, 1)
    barrier = Barrier(2, timeout=15)

    def create_with_stale_snapshot(actor_id: str) -> str:
        with sessions() as db:
            # Open a REPEATABLE READ snapshot before locking Food to prove the
            # committed MySQL probe + PK re-check prevents duplicate inserts.
            assert db.scalar(select(func.count(FoodPlanItem.id))) == 1
            barrier.wait()
            try:
                created = create_plan_items(
                    db,
                    family_id="shared-family",
                    user_id=actor_id,
                    specs=[
                        FoodPlanCreateSpec(
                            food_id="shared-food",
                            plan_date=target_date,
                            meal_type=MealType.LUNCH,
                            note=f"by-{actor_id}",
                        )
                    ],
                )
                db.commit()
                return f"created:{created[0].id}"
            except FoodPlanConflict as exc:
                db.rollback()
                assert exc.code == "food_plan_duplicate_planned"
                assert exc.existing_plan_item_id is not None
                return f"conflict:{exc.existing_plan_item_id}"

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(create_with_stale_snapshot, actor_id) for actor_id in ("creator", "member")]
        outcomes = [future.result(timeout=25) for future in futures]

    created_outcomes = [item for item in outcomes if item.startswith("created:")]
    conflict_outcomes = [item for item in outcomes if item.startswith("conflict:")]
    assert len(created_outcomes) == 1
    assert len(conflict_outcomes) == 1
    assert conflict_outcomes[0].split(":", 1)[1] == created_outcomes[0].split(":", 1)[1]
    with sessions() as db:
        rows = list(
            db.scalars(
                select(FoodPlanItem).where(
                    FoodPlanItem.family_id == "shared-family",
                    FoodPlanItem.food_id == "shared-food",
                    FoodPlanItem.plan_date == target_date,
                    FoodPlanItem.meal_type == MealType.LUNCH,
                    FoodPlanItem.status == "planned",
                )
            )
        )
        assert len(rows) == 1


def test_stale_read_view_create_succeeds_after_concurrent_skip_on_mysql(shared_plan_database) -> None:
    database, sessions, _ = shared_plan_database
    database.upgrade("head")
    with sessions() as stale_db:
        # Establish a REPEATABLE READ snapshot while shared-plan is still planned.
        seen_before = stale_db.scalar(
            select(FoodPlanItem.status).where(FoodPlanItem.id == "shared-plan")
        )
        assert seen_before == "planned"

        # Another transaction marks shared-plan as skipped and commits.
        with sessions() as skipper_db:
            update_plan_item(
                skipper_db,
                family_id="shared-family",
                user_id="member",
                item_id="shared-plan",
                spec=FoodPlanUpdateSpec(status="skipped"),
            )
            skipper_db.commit()

        # Despite stale_db's old snapshot still showing shared-plan as planned,
        # PK FOR UPDATE re-verification sees the committed skip and allows creating a new plan.
        created = create_plan_items(
            stale_db,
            family_id="shared-family",
            user_id="creator",
            specs=[
                FoodPlanCreateSpec(
                    food_id="shared-food",
                    plan_date=date(2099, 5, 20),
                    meal_type=MealType.DINNER,
                    note="跳过后重建",
                )
            ],
        )
        stale_db.commit()
        assert len(created) == 1
        assert created[0].id != "shared-plan"


def test_concurrent_creates_for_distinct_foods_do_not_deadlock(shared_plan_database) -> None:
    database, sessions, _ = shared_plan_database
    database.upgrade("head")
    with sessions() as db:
        db.add(Food(id="shared-food-2", family_id="shared-family", name="酸奶", type=FoodType.INSTANT))
        db.commit()

    target_date = date(2099, 6, 2)
    barrier = Barrier(2, timeout=15)

    def create_distinct(actor_id: str, food_id: str) -> str:
        with sessions() as db:
            barrier.wait()
            created = create_plan_items(
                db,
                family_id="shared-family",
                user_id=actor_id,
                specs=[
                    FoodPlanCreateSpec(
                        food_id=food_id,
                        plan_date=target_date,
                        meal_type=MealType.DINNER,
                    )
                ],
            )
            db.commit()
            return created[0].id

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(create_distinct, "creator", "shared-food"),
            executor.submit(create_distinct, "member", "shared-food-2"),
        ]
        created_ids = [future.result(timeout=25) for future in futures]

    assert len(set(created_ids)) == 2


def test_mysql_pool_exhaustion_fails_closed_under_stale_read_view(shared_plan_database) -> None:
    database, sessions, engine = shared_plan_database
    database.upgrade("head")
    target_date = date(2099, 6, 3)

    # Open a stale REPEATABLE READ snapshot on session A while the target slot is empty.
    with sessions() as stale_db:
        assert stale_db.scalar(
            select(func.count(FoodPlanItem.id)).where(
                FoodPlanItem.family_id == "shared-family",
                FoodPlanItem.plan_date == target_date,
            )
        ) == 0

        # Session B inserts and commits a planned item into that slot.
        with sessions() as writer_db:
            created = create_plan_items(
                writer_db,
                family_id="shared-family",
                user_id="member",
                specs=[
                    FoodPlanCreateSpec(
                        food_id="shared-food",
                        plan_date=target_date,
                        meal_type=MealType.DINNER,
                    )
                ],
            )
            writer_db.commit()
            assert len(created) == 1

        # Saturate every remaining connection in the QueuePool so the committed probe cannot run.
        pool = engine.pool
        capacity = pool.size() + pool._max_overflow
        held_conns = []
        try:
            while pool.checkedout() < capacity:
                held_conns.append(engine.connect())
            with pytest.raises(FoodPlanConflict) as exc_info:
                create_plan_items(
                    stale_db,
                    family_id="shared-family",
                    user_id="creator",
                    specs=[
                        FoodPlanCreateSpec(
                            food_id="shared-food",
                            plan_date=target_date,
                            meal_type=MealType.DINNER,
                        )
                    ],
                )
            assert exc_info.value.code == "food_plan_targets_changed"
            stale_db.rollback()
        finally:
            for conn in held_conns:
                conn.close()

    with sessions() as db:
        rows = list(
            db.scalars(
                select(FoodPlanItem).where(
                    FoodPlanItem.family_id == "shared-family",
                    FoodPlanItem.food_id == "shared-food",
                    FoodPlanItem.plan_date == target_date,
                    FoodPlanItem.meal_type == MealType.DINNER,
                    FoodPlanItem.status == "planned",
                )
            )
        )
        assert len(rows) == 1


def test_food_rename_under_stale_read_view_reindexes_concurrently_created_plan(shared_plan_database) -> None:
    database, sessions, _ = shared_plan_database
    database.upgrade("head")
    target_date = date(2099, 6, 4)

    with sessions() as rename_db:
        # Simulate auth/pre-read establishing an earlier REPEATABLE READ snapshot.
        food_version = rename_db.scalar(select(Food.row_version).where(Food.id == "shared-food"))
        assert food_version is not None

        # Another transaction creates a new plan for shared-food and commits.
        with sessions() as planner_db:
            concurrent_plan = create_plan_items(
                planner_db,
                family_id="shared-family",
                user_id="member",
                specs=[
                    FoodPlanCreateSpec(
                        food_id="shared-food",
                        plan_date=target_date,
                        meal_type=MealType.BREAKFAST,
                    )
                ],
            )[0]
            planner_db.commit()
            concurrent_plan_id = concurrent_plan.id

        # Rename shared-food on the stale-snapshot session and commit.
        update_food(
            rename_db,
            family_id="shared-family",
            user_id="creator",
            food_id="shared-food",
            payload=UpdateFoodRequest(
                name="无糖豆浆",
                type=FoodType.INSTANT,
                category="饮品",
                flavor_tags=[],
                suitable_meal_types=[MealType.BREAKFAST],
                source_name="",
                purchase_source="",
                scene="",
                notes="",
                routine_note="",
                price=None,
                rating=None,
                repurchase=False,
                expiry_date=None,
                stock_quantity=None,
                stock_unit="盒",
                favorite=False,
                media_ids=[],
                expected_row_version=int(food_version),
            ),
            expected_row_version=int(food_version),
        )
        rename_db.commit()

    with sessions() as db:
        reindexed_plan_ids = set(
            db.scalars(
                select(SearchIndexJob.entity_id).where(
                    SearchIndexJob.family_id == "shared-family",
                    SearchIndexJob.entity_type == "meal_plan",
                    SearchIndexJob.target_name == "无糖豆浆",
                )
            )
        )
        assert {"shared-plan", concurrent_plan_id}.issubset(reindexed_plan_ids)


def test_single_connection_mysql_pool_allows_create_and_update_and_blocks_duplicates(shared_plan_database) -> None:
    database, _, _ = shared_plan_database
    database.upgrade("head")

    single_engine = create_engine(
        database.url,
        pool_pre_ping=True,
        pool_size=1,
        max_overflow=0,
    )
    single_sessions = sessionmaker(bind=single_engine, expire_on_commit=False, autoflush=False)
    try:
        # Clean REST path: auth read transaction ended via rollback() before locking parent Food.
        with single_sessions() as db:
            assert db.scalar(select(User.id).where(User.id == "creator")) == "creator"
            db.rollback()
            plan_1 = create_plan_items(
                db,
                family_id="shared-family",
                user_id="creator",
                specs=[
                    FoodPlanCreateSpec(
                        food_id="shared-food",
                        plan_date=date(2099, 7, 1),
                        meal_type=MealType.DINNER,
                        note="单连接空槽1",
                    )
                ],
            )[0]
            db.commit()
            plan_1_id = plan_1.id

        with single_sessions() as db:
            assert db.scalar(select(User.id).where(User.id == "member")) == "member"
            db.rollback()
            plan_2 = create_plan_items(
                db,
                family_id="shared-family",
                user_id="member",
                specs=[
                    FoodPlanCreateSpec(
                        food_id="shared-food",
                        plan_date=date(2099, 7, 2),
                        meal_type=MealType.DINNER,
                        note="单连接空槽2",
                    )
                ],
            )[0]
            db.commit()
            plan_2_id = plan_2.id

        # Duplicate create on an occupied slot still returns food_plan_duplicate_planned.
        with single_sessions() as db:
            assert db.scalar(select(User.id).where(User.id == "creator")) == "creator"
            db.rollback()
            with pytest.raises(FoodPlanConflict) as dup_exc:
                create_plan_items(
                    db,
                    family_id="shared-family",
                    user_id="creator",
                    specs=[
                        FoodPlanCreateSpec(
                            food_id="shared-food",
                            plan_date=date(2099, 7, 1),
                            meal_type=MealType.DINNER,
                        )
                    ],
                )
            assert dup_exc.value.code == "food_plan_duplicate_planned"
            assert dup_exc.value.existing_plan_item_id == plan_1_id
            db.rollback()

        # Moving plan_2 to an empty slot succeeds; moving it onto plan_1's slot fails with duplicate.
        with single_sessions() as db:
            assert db.scalar(select(User.id).where(User.id == "member")) == "member"
            db.rollback()
            moved = update_plan_item(
                db,
                family_id="shared-family",
                user_id="member",
                item_id=plan_2_id,
                spec=FoodPlanUpdateSpec(plan_date=date(2099, 7, 3)),
            )
            db.commit()
            assert moved.plan_date == date(2099, 7, 3)

        with single_sessions() as db:
            assert db.scalar(select(User.id).where(User.id == "member")) == "member"
            db.rollback()
            with pytest.raises(FoodPlanConflict) as move_dup_exc:
                update_plan_item(
                    db,
                    family_id="shared-family",
                    user_id="member",
                    item_id=plan_2_id,
                    spec=FoodPlanUpdateSpec(plan_date=date(2099, 7, 1)),
                )
            assert move_dup_exc.value.code == "food_plan_duplicate_planned"
            assert move_dup_exc.value.existing_plan_item_id == plan_1_id
            db.rollback()

        # An already-open transaction (stale REPEATABLE READ snapshot) still fails closed when pool has no spare slot.
        with single_sessions() as db:
            assert db.scalar(select(func.count(FoodPlanItem.id))) == 3
            with pytest.raises(FoodPlanConflict) as stale_exc:
                create_plan_items(
                    db,
                    family_id="shared-family",
                    user_id="creator",
                    specs=[
                        FoodPlanCreateSpec(
                            food_id="shared-food",
                            plan_date=date(2099, 7, 4),
                            meal_type=MealType.DINNER,
                        )
                    ],
                )
            assert stale_exc.value.code == "food_plan_targets_changed"
            db.rollback()
    finally:
        single_engine.dispose()


def test_food_rename_under_stale_read_view_and_full_pool_reindexes_concurrent_plan_via_food_job(
    shared_plan_database,
) -> None:
    database, sessions, engine = shared_plan_database
    database.upgrade("head")
    target_date = date(2099, 7, 5)

    def _drain_queued_jobs() -> list[tuple[str, str]]:
        processed: list[tuple[str, str]] = []
        while True:
            with sessions() as job_db:
                next_job = job_db.scalar(
                    select(SearchIndexJob)
                    .where(
                        SearchIndexJob.family_id == "shared-family",
                        SearchIndexJob.status.in_(("queued", "pending")),
                    )
                    .order_by(SearchIndexJob.created_at.asc(), SearchIndexJob.id.asc())
                )
                if next_job is None:
                    break
                job_id, entity_type, entity_id = next_job.id, next_job.entity_type, next_job.entity_id
            process_search_index_job(job_id, session_factory=sessions)
            processed.append((entity_type, entity_id))
        return processed

    with sessions() as rename_db:
        # Establish an earlier REPEATABLE READ snapshot before concurrent plan creation.
        food_version = rename_db.scalar(select(Food.row_version).where(Food.id == "shared-food"))
        assert food_version is not None

        # Another transaction creates a new plan for shared-food and runs its initial search index job.
        with sessions() as planner_db:
            concurrent_plan = create_plan_items(
                planner_db,
                family_id="shared-family",
                user_id="member",
                specs=[
                    FoodPlanCreateSpec(
                        food_id="shared-food",
                        plan_date=target_date,
                        meal_type=MealType.BREAKFAST,
                    )
                ],
            )[0]
            planner_db.commit()
            concurrent_plan_id = concurrent_plan.id

        _drain_queued_jobs()
        with sessions() as check_db:
            initial_doc = check_db.scalar(
                select(SearchDocument).where(
                    SearchDocument.family_id == "shared-family",
                    SearchDocument.entity_type == "meal_plan",
                    SearchDocument.entity_id == concurrent_plan_id,
                )
            )
            assert initial_doc is not None
            assert initial_doc.title_text == "牛奶"
            assert initial_doc.metadata_json["food_name"] == "牛奶"

        # Saturate every remaining connection in the pool so write-time committed ID probing returns [].
        pool = engine.pool
        capacity = pool.size() + pool._max_overflow
        held_conns = []
        try:
            while pool.checkedout() < capacity:
                held_conns.append(engine.connect())
            update_food(
                rename_db,
                family_id="shared-family",
                user_id="creator",
                food_id="shared-food",
                payload=UpdateFoodRequest(
                    name="无糖豆浆",
                    type=FoodType.INSTANT,
                    category="饮品",
                    flavor_tags=[],
                    suitable_meal_types=[MealType.BREAKFAST],
                    source_name="",
                    purchase_source="",
                    scene="",
                    notes="",
                    routine_note="",
                    price=None,
                    rating=None,
                    repurchase=False,
                    expiry_date=None,
                    stock_quantity=None,
                    stock_unit="盒",
                    favorite=False,
                    media_ids=[],
                    expected_row_version=int(food_version),
                ),
                expected_row_version=int(food_version),
            )
            rename_db.commit()
        finally:
            for conn in held_conns:
                conn.close()

    # Confirm write-time cascade missed concurrent_plan_id while pool was saturated.
    with sessions() as check_db:
        queued_concurrent_before = list(
            check_db.scalars(
                select(SearchIndexJob.id).where(
                    SearchIndexJob.family_id == "shared-family",
                    SearchIndexJob.entity_type == "meal_plan",
                    SearchIndexJob.entity_id == concurrent_plan_id,
                    SearchIndexJob.status.in_(("queued", "pending")),
                )
            )
        )
        assert queued_concurrent_before == []

    # Draining the post-commit food index job must detect the stale meal_plan document and converge it.
    processed = _drain_queued_jobs()
    assert ("food", "shared-food") in processed
    assert ("meal_plan", concurrent_plan_id) in processed

    with sessions() as check_db:
        updated_doc = check_db.scalar(
            select(SearchDocument).where(
                SearchDocument.family_id == "shared-family",
                SearchDocument.entity_type == "meal_plan",
                SearchDocument.entity_id == concurrent_plan_id,
            )
        )
        assert updated_doc is not None
        assert updated_doc.title_text == "无糖豆浆"
        assert updated_doc.metadata_json["food_name"] == "无糖豆浆"
