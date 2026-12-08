from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.enums import (
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    MembershipStatus,
    UserRole,
)
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIConversation,
    AIMessage,
    AITaskDraft,
    Base,
    Family,
    Ingredient,
    Membership,
    ShoppingListItem,
    User,
)
from app.schemas.shopping import CreateShoppingListItemRequest
from app.services.ai_auto_execution.policy_types import TrustedResolutionSource
from app.services.shopping_writes import create_or_merge_shopping_item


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


def _ensure_test_mysql_database(url: str) -> None:
    parsed = make_url(url)
    database = parsed.database
    assert database is not None and "`" not in database
    admin_url = URL.create(
        drivername=parsed.drivername,
        username=parsed.username,
        password=parsed.password,
        host=parsed.host,
        port=parsed.port,
        database=None,
        query=parsed.query,
    )
    admin_engine = create_engine(
        admin_url,
        poolclass=NullPool,
        isolation_level="AUTOCOMMIT",
        future=True,
    )
    try:
        with admin_engine.connect() as connection:
            connection.execute(
                text(
                    f"CREATE DATABASE IF NOT EXISTS `{database}` "
                    "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            )
    finally:
        admin_engine.dispose()


@pytest.fixture()
def mysql_shopping_context() -> Iterator[dict[str, Any]]:
    url = _require_test_mysql_url()
    _ensure_test_mysql_database(url)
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
    family_id = "family-shopping-mysql"
    user_id = "user-shopping-mysql"
    with SessionLocal() as db:
        db.add_all(
            [
                Family(id=family_id, name="购物并发家庭", motto="", location=""),
                User(
                    id=user_id,
                    username="shopping-mysql-owner",
                    display_name="Owner",
                    avatar_seed="",
                    is_active=True,
                ),
                Membership(
                    id="membership-shopping-mysql",
                    family_id=family_id,
                    user_id=user_id,
                    role=UserRole.OWNER,
                    status=MembershipStatus.ACTIVE,
                ),
                Ingredient(
                    id="ingredient-mysql-tomato",
                    family_id=family_id,
                    name="番茄",
                    category="蔬菜",
                    default_unit="个",
                    unit_conversions=[],
                    quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                    default_storage="冷藏",
                    default_expiry_mode=IngredientExpiryMode.NONE,
                    notes="",
                    created_by=user_id,
                    updated_by=user_id,
                ),
                Ingredient(
                    id="ingredient-mysql-egg",
                    family_id=family_id,
                    name="鸡蛋",
                    category="蛋奶",
                    default_unit="个",
                    unit_conversions=[],
                    quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                    default_storage="冷藏",
                    default_expiry_mode=IngredientExpiryMode.NONE,
                    notes="",
                    created_by=user_id,
                    updated_by=user_id,
                ),
                Ingredient(
                    id="ingredient-mysql-salt",
                    family_id=family_id,
                    name="食盐",
                    category="调味",
                    default_unit="袋",
                    unit_conversions=[],
                    quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                    default_storage="常温",
                    default_expiry_mode=IngredientExpiryMode.NONE,
                    notes="",
                    created_by=user_id,
                    updated_by=user_id,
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


def test_concurrent_distinct_ingredient_adds_do_not_deadlock_on_empty_shopping_list(
    mysql_shopping_context: dict[str, Any],
) -> None:
    SessionLocal = mysql_shopping_context["SessionLocal"]
    family_id = mysql_shopping_context["family_id"]
    user_id = mysql_shopping_context["user_id"]

    # Matches frontend Promise.allSettled adding multiple distinct ingredients concurrently
    # on an empty shopping_list_items table under MySQL REPEATABLE READ (must not deadlock 1213).
    def _add(ingredient_id: str, title: str, qty: float) -> str:
        with SessionLocal() as db:
            # Simulate auth read + read-only snapshot reset in REST create_shopping_item.
            assert db.get(User, user_id) is not None
            if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
                db.rollback()
            result = create_or_merge_shopping_item(
                db,
                family_id=family_id,
                user_id=user_id,
                payload=CreateShoppingListItemRequest(
                    title=title,
                    quantity=qty,
                    unit="个",
                    ingredient_id=ingredient_id,
                    reason="并发添加",
                ),
            )
            db.commit()
            return result.item.id

    item_ids = _run_barriered(
        [
            lambda: _add("ingredient-mysql-tomato", "番茄", 2),
            lambda: _add("ingredient-mysql-egg", "鸡蛋", 6),
        ]
    )
    assert len(set(item_ids)) == 2


def test_concurrent_same_ingredient_adds_merge_into_single_row_under_repeatable_read(
    mysql_shopping_context: dict[str, Any],
) -> None:
    SessionLocal = mysql_shopping_context["SessionLocal"]
    family_id = mysql_shopping_context["family_id"]
    user_id = mysql_shopping_context["user_id"]

    def _add_same(qty: float, reason: str) -> str:
        with SessionLocal() as db:
            # Simulate get_current_auth reading User/Membership before route resets read-only snapshot.
            assert db.get(User, user_id) is not None
            if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
                db.rollback()
            result = create_or_merge_shopping_item(
                db,
                family_id=family_id,
                user_id=user_id,
                payload=CreateShoppingListItemRequest(
                    title="番茄",
                    quantity=qty,
                    unit="个",
                    ingredient_id="ingredient-mysql-tomato",
                    reason=reason,
                ),
            )
            db.commit()
            return result.item.id

    item_ids = _run_barriered(
        [
            lambda: _add_same(2, "周三炒蛋"),
            lambda: _add_same(3, "周四炖汤"),
        ]
    )
    assert len(set(item_ids)) == 1

    with SessionLocal() as verify_db:
        rows = list(
            verify_db.scalars(
                select(ShoppingListItem).where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.ingredient_id == "ingredient-mysql-tomato",
                )
            )
        )
        assert len(rows) == 1
        assert rows[0].quantity == Decimal("5.00")
        assert set(rows[0].reason.split("；")) == {"周三炒蛋", "周四炖汤"}


def test_ai_stale_repeatable_read_snapshot_merges_rest_committed_shopping_item(
    mysql_shopping_context: dict[str, Any],
) -> None:
    SessionLocal = mysql_shopping_context["SessionLocal"]
    family_id = mysql_shopping_context["family_id"]
    user_id = mysql_shopping_context["user_id"]

    # Interleaved cross-entry sequence under MySQL REPEATABLE READ:
    # 1. AI approval transaction starts and opens an early Read View (cannot rollback).
    # 2. REST POST commits 2 tomatoes.
    # 3. AI approval locks parent Ingredient and adds 3 tomatoes inside its original txn.
    # Expected: single merged shopping item with quantity 5.00 (no duplicate row).
    with SessionLocal() as ai_db:
        # Open AI transaction's REPEATABLE READ snapshot BEFORE REST inserts.
        tomato = ai_db.get(Ingredient, "ingredient-mysql-tomato")
        assert tomato is not None
        assert (
            ai_db.scalar(
                select(ShoppingListItem.id).where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.ingredient_id == "ingredient-mysql-tomato",
                )
            )
            is None
        )

        # Concurrent REST request creates & commits 2 tomatoes on another connection.
        with SessionLocal() as rest_db:
            rest_result = create_or_merge_shopping_item(
                rest_db,
                family_id=family_id,
                user_id=user_id,
                payload=CreateShoppingListItemRequest(
                    title="番茄",
                    quantity=2,
                    unit="个",
                    ingredient_id="ingredient-mysql-tomato",
                    reason="REST添加",
                ),
            )
            rest_db.commit()
            rest_item_id = rest_result.item.id

        # AI transaction now executes without resetting its active transaction.
        ai_result = create_or_merge_shopping_item(
            ai_db,
            family_id=family_id,
            user_id=user_id,
            payload=CreateShoppingListItemRequest(
                title="番茄",
                quantity=3,
                unit="个",
                ingredient_id="ingredient-mysql-tomato",
                reason="AI审批",
            ),
            allow_free_text=False,
        )
        ai_db.commit()

        assert ai_result.merged is True
        assert ai_result.item.id == rest_item_id
        assert ai_result.before_snapshot == {"quantity": 2.0, "unit": "个", "notes": "REST添加"}

    with SessionLocal() as verify_db:
        rows = list(
            verify_db.scalars(
                select(ShoppingListItem).where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.ingredient_id == "ingredient-mysql-tomato",
                )
            )
        )
        assert len(rows) == 1
        assert rows[0].quantity == Decimal("5.00")
        assert set(rows[0].reason.split("；")) == {"REST添加", "AI审批"}


def _seed_ai_route_context(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    suffix: str,
    prompt: str,
) -> tuple[str, str, str]:
    conv_id = f"conv-shopping-mysql-{suffix}"
    msg_id = f"msg-shopping-mysql-{suffix}"
    run_id = f"run-shopping-mysql-{suffix}"
    conversation = AIConversation(
        id=conv_id,
        family_id=family_id,
        owner_user_id=user_id,
        prompt=prompt,
        response="",
        context={},
        created_by=user_id,
    )
    message = AIMessage(
        id=msg_id,
        family_id=family_id,
        conversation_id=conv_id,
        role="assistant",
        content="",
        content_type="parts",
        parts=[],
        status="running",
        created_by=user_id,
    )
    run = AIAgentRun(
        id=run_id,
        family_id=family_id,
        conversation_id=conv_id,
        message_id=msg_id,
        agent_key="workspace_orchestrator",
        feature_key="ai_workspace_chat",
        intent="shopping_list",
        input_summary=prompt,
        context_summary={},
        output_summary="",
        status="running",
        model="fake-model",
        input={"prompt": prompt},
        output={},
        tool_calls=[],
        created_by=user_id,
    )
    db.add(conversation)
    db.flush()
    db.add(message)
    db.flush()
    db.add(run)
    db.flush()
    message.run_id = run_id
    db.commit()
    return conv_id, msg_id, run_id


def test_mysql_stale_snapshot_partial_untracked_create_routes_to_manual_confirmation(
    mysql_shopping_context: dict[str, Any],
) -> None:
    import app.ai  # noqa: F401 - initialize app.ai before routing/revert imports
    from app.services.ai_operations.routing import DraftRouteRequest, route_draft
    from app.services.ai_revert.registry import ai_revert_adapter_registry

    SessionLocal = mysql_shopping_context["SessionLocal"]
    family_id = mysql_shopping_context["family_id"]
    user_id = mysql_shopping_context["user_id"]

    with SessionLocal() as seed_db:
        conv_id, msg_id, run_id = _seed_ai_route_context(
            seed_db,
            family_id=family_id,
            user_id=user_id,
            suffix="partial",
            prompt="把食盐和3个番茄加入购物清单",
        )

    with SessionLocal() as ai_db:
        # 1. Open AI transaction's REPEATABLE READ snapshot BEFORE another member adds salt.
        assert ai_db.get(Ingredient, "ingredient-mysql-salt") is not None
        assert (
            ai_db.scalar(
                select(ShoppingListItem.id).where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.ingredient_id == "ingredient-mysql-salt",
                )
            )
            is None
        )

        # 2. Another member adds salt with the same reason and commits.
        with SessionLocal() as member_db:
            create_or_merge_shopping_item(
                member_db,
                family_id=family_id,
                user_id=user_id,
                payload=CreateShoppingListItemRequest(
                    title="食盐",
                    quantity=1,
                    unit="袋",
                    ingredient_id="ingredient-mysql-salt",
                    reason="做饭用",
                ),
            )
            member_db.commit()

        # 3. AI routes [salt (already satisfied), 3 tomatoes (new)] inside its stale snapshot.
        # Partial satisfaction MUST degrade to manual_confirmation (0 tomatoes auto-written).
        payload = {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list_operation.v1",
            "sourceDraftId": None,
            "operations": [
                {
                    "operationId": "op-mysql-salt",
                    "action": "create",
                    "payload": {
                        "title": "食盐",
                        "quantity": 1,
                        "unit": "袋",
                        "ingredient_id": "ingredient-mysql-salt",
                        "food_id": None,
                        "quantity_mode": "not_track_quantity",
                        "display_label": "需要补充",
                        "reason": "做饭用",
                    },
                },
                {
                    "operationId": "op-mysql-tomato",
                    "action": "create",
                    "payload": {
                        "title": "番茄",
                        "quantity": 3,
                        "unit": "个",
                        "ingredient_id": "ingredient-mysql-tomato",
                        "food_id": None,
                        "quantity_mode": "track_quantity",
                        "display_label": None,
                        "reason": "炒蛋",
                    },
                },
            ],
        }
        outcome = route_draft(
            ai_db,
            DraftRouteRequest(
                family_id=family_id,
                actor_user_id=user_id,
                conversation_id=conv_id,
                message_id=msg_id,
                run_id=run_id,
                draft_type="shopping_list",
                payload=payload,
                intent_evidence_input={
                    "intentClarity": "explicit_complete",
                    "sourceQuotes": [
                        {"fields": ["operations[0].action", "operations[1].action"], "text": "加入购物清单"}
                    ],
                    "resolutionSources": [
                        {
                            "fields": [
                                "operations[0].payload.ingredient_id",
                                "operations[1].payload.ingredient_id",
                                "operations[1].payload.quantity",
                                "operations[1].payload.unit",
                            ],
                            "kind": "conversation_artifact",
                            "referenceId": "art-mysql-partial",
                            "entityId": "subj-mysql-partial",
                            "rowVersion": 1,
                        }
                    ],
                    "ambiguityCodes": [],
                    "defaultedFields": [],
                },
                schema_version="shopping_list_operation.v1",
                tool_name="shopping_list.create_draft",
                skill_approval_policy="draft_then_policy",
                current_message="把食盐和3个番茄加入购物清单",
                trusted_resolution_sources={
                    "art-mysql-partial": TrustedResolutionSource(
                        kind="conversation_artifact",
                        reference_id="art-mysql-partial",
                        family_id=family_id,
                        entity_versions={"subj-mysql-partial": 1},
                        entity_values={
                            "subj-mysql-partial": {
                                "operations[0].payload.ingredient_id": "ingredient-mysql-salt",
                                "operations[1].payload.ingredient_id": "ingredient-mysql-tomato",
                                "operations[1].payload.quantity": 3,
                                "operations[1].payload.unit": "个",
                            }
                        },
                    )
                },
                continuation={},
            ),
            registered_revert_adapters=ai_revert_adapter_registry.keys,
        )
        ai_db.commit()

        assert outcome.status == "waiting_approval"
        assert outcome.approval_id is not None

    with SessionLocal() as verify_db:
        approvals = list(
            verify_db.scalars(
                select(AIApprovalRequest).where(
                    AIApprovalRequest.family_id == family_id,
                    AIApprovalRequest.run_id == run_id,
                )
            )
        )
        assert len(approvals) == 1
        assert approvals[0].status == "pending"
        tomato_rows = list(
            verify_db.scalars(
                select(ShoppingListItem).where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.ingredient_id == "ingredient-mysql-tomato",
                )
            )
        )
        assert tomato_rows == []


def test_mysql_stale_snapshot_changed_untracked_reason_never_marks_no_change(
    mysql_shopping_context: dict[str, Any],
) -> None:
    import app.ai  # noqa: F401 - initialize app.ai before routing/revert imports
    from app.services.ai_operations.routing import DraftRouteRequest, route_draft
    from app.services.ai_revert.registry import ai_revert_adapter_registry

    SessionLocal = mysql_shopping_context["SessionLocal"]
    family_id = mysql_shopping_context["family_id"]
    user_id = mysql_shopping_context["user_id"]

    with SessionLocal() as seed_db:
        salt_item = ShoppingListItem(
            id="shopping-mysql-salt-marinate",
            family_id=family_id,
            ingredient_id="ingredient-mysql-salt",
            title="食盐",
            quantity=Decimal("1.00"),
            unit="袋",
            quantity_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
            display_label="需要补充",
            reason="腌肉",
            done=False,
            created_by=user_id,
            updated_by=user_id,
        )
        seed_db.add(salt_item)
        conv_id, msg_id, run_id = _seed_ai_route_context(
            seed_db,
            family_id=family_id,
            user_id=user_id,
            suffix="reason-changed",
            prompt="把食盐加入购物清单用于腌肉",
        )

    payload = {
        "draftType": "shopping_list",
        "schemaVersion": "shopping_list_operation.v1",
        "sourceDraftId": None,
        "operations": [
            {
                "operationId": "op-mysql-salt-marinate",
                "action": "create",
                "payload": {
                    "title": "食盐",
                    "quantity": 1,
                    "unit": "袋",
                    "ingredient_id": "ingredient-mysql-salt",
                    "food_id": None,
                    "quantity_mode": "not_track_quantity",
                    "display_label": "需要补充",
                    "reason": "腌肉",
                },
            }
        ],
    }

    with SessionLocal() as ai_db:
        # 1. Open AI transaction's REPEATABLE READ snapshot seeing reason="腌肉".
        stale_row = ai_db.get(ShoppingListItem, "shopping-mysql-salt-marinate")
        assert stale_row is not None
        assert stale_row.reason == "腌肉"

        # 2. Another member changes reason from "腌肉" -> "煲汤" and commits.
        with SessionLocal() as member_db:
            member_row = member_db.get(ShoppingListItem, "shopping-mysql-salt-marinate")
            assert member_row is not None
            member_row.reason = "煲汤"
            member_row.updated_by = user_id
            member_db.commit()

        # 3. Full route_draft MUST NOT mark the draft as no_change; it appends "腌肉" onto "煲汤".
        outcome = route_draft(
            ai_db,
            DraftRouteRequest(
                family_id=family_id,
                actor_user_id=user_id,
                conversation_id=conv_id,
                message_id=msg_id,
                run_id=run_id,
                draft_type="shopping_list",
                payload=payload,
                intent_evidence_input={
                    "intentClarity": "explicit_complete",
                    "sourceQuotes": [{"fields": ["operations[0].action"], "text": "加入购物清单"}],
                    "resolutionSources": [
                        {
                            "fields": ["operations[0].payload.ingredient_id"],
                            "kind": "conversation_artifact",
                            "referenceId": "art-mysql-marinate",
                            "entityId": "subj-mysql-marinate",
                            "rowVersion": 1,
                        }
                    ],
                    "ambiguityCodes": [],
                    "defaultedFields": [],
                },
                schema_version="shopping_list_operation.v1",
                tool_name="shopping_list.create_draft",
                skill_approval_policy="draft_then_policy",
                current_message="把食盐加入购物清单用于腌肉",
                trusted_resolution_sources={
                    "art-mysql-marinate": TrustedResolutionSource(
                        kind="conversation_artifact",
                        reference_id="art-mysql-marinate",
                        family_id=family_id,
                        entity_versions={"subj-mysql-marinate": 1},
                        entity_values={
                            "subj-mysql-marinate": {
                                "operations[0].payload.ingredient_id": "ingredient-mysql-salt",
                            }
                        },
                    )
                },
                continuation={},
            ),
            registered_revert_adapters=ai_revert_adapter_registry.keys,
        )
        ai_db.commit()

        assert outcome.status == "auto_executed"
        draft = ai_db.get(AITaskDraft, outcome.draft_id)
        assert draft is not None
        assert draft.status != "no_change"

    with SessionLocal() as verify_db:
        final_row = verify_db.get(ShoppingListItem, "shopping-mysql-salt-marinate")
        assert final_row is not None
        assert final_row.reason == "煲汤；腌肉"
