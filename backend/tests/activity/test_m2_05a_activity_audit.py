from __future__ import annotations

from collections.abc import Iterator
import base64
from datetime import date, timedelta
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.recipe import recipe_create_cook_draft
from app.core.deps import get_current_auth
from app.core.enums import (
    ActivityAction,
    ActivityHighlightKind,
    MembershipStatus,
    UserRole,
)
from app.core.utils import utcnow
from app.db.session import get_db
from app.main import app as fastapi_app
from app.models.domain import (
    ActivityLog,
    Family,
    Food,
    Membership,
    User,
)
from app.models.family_model_settings import FamilyModelSettings
from app.services.ai_operations.meal_logs import execute_meal_log_draft_receipt
from app.services.ai_operations.recipe_cook import execute_recipe_cook_draft
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.family_model_settings.credentials import (
    FamilyModelCredentialCipher,
    create_provider_profile,
    decode_family_model_credential_keyring,
)
from app.services.family_model_settings.deletion import delete_provider_profile
from app.services.family_model_settings.network_policy import ProviderNetworkPolicy
from app.services.family_model_settings.types import (
    CreateProviderProfileCommand,
    DeleteProviderProfileCommand,
)


@pytest.fixture()
def audit_env() -> Iterator[tuple[TestClient, sessionmaker[Session], dict[str, str]]]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Family.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    with SessionLocal() as db:
        family = Family(id="fam-act", name="审计测试家庭")
        user = User(id="user-act", username="act_owner", display_name="测试成员")
        membership = Membership(
            id="mem-act",
            family_id=family.id,
            user_id=user.id,
            role=UserRole.OWNER,
            status=MembershipStatus.ACTIVE,
        )
        db.add_all([family, user, membership])
        db.commit()

    def override_get_db() -> Iterator[Session]:
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def override_auth() -> tuple[User, Membership]:
        with SessionLocal() as db:
            u = db.get(User, "user-act")
            m = db.get(Membership, "mem-act")
            assert u is not None and m is not None
            return u, m

    fastapi_app.dependency_overrides[get_db] = override_get_db
    fastapi_app.dependency_overrides[get_current_auth] = override_auth
    try:
        yield TestClient(fastapi_app), SessionLocal, {"family_id": "fam-act", "user_id": "user-act"}
    finally:
        fastapi_app.dependency_overrides.clear()
        engine.dispose()


def _latest_activity(db: Session, family_id: str, entity_type: str, entity_id: str) -> ActivityLog:
    row = db.scalar(
        select(ActivityLog)
        .where(
            ActivityLog.family_id == family_id,
            ActivityLog.entity_type == entity_type,
            ActivityLog.entity_id == entity_id,
        )
        .order_by(ActivityLog.created_at.desc())
    )
    assert row is not None
    return row


def _highlight_rows(db: Session, family_id: str) -> list[ActivityLog]:
    return list(
        db.scalars(
            select(ActivityLog)
            .where(
                ActivityLog.family_id == family_id,
                ActivityLog.highlight_kind.is_not(None),
            )
            .order_by(ActivityLog.created_at.desc())
        )
    )


def _clear_highlights(db: Session, family_id: str) -> None:
    for row in _highlight_rows(db, family_id):
        row.highlight_kind = None
        row.highlight_summary = None
    db.commit()


def test_all_five_delete_operations_record_activity_action_delete(
    audit_env: tuple[TestClient, sessionmaker[Session], dict[str, str]],
) -> None:
    client, SessionLocal, ids = audit_env

    # 1. Delete recipe -> ActivityAction.DELETE
    tofu_ing = client.post(
        "/api/ingredients",
        json={
            "name": "嫩豆腐",
            "category": "豆制品",
            "default_unit": "盒",
            "default_storage": "冷藏",
            "default_expiry_mode": "none",
            "notes": "",
            "media_ids": [],
        },
    )
    assert tofu_ing.status_code == 201
    rec_resp = client.post(
        "/api/recipes",
        json={
            "title": "待删菜谱",
            "servings": 2,
            "prep_minutes": 10,
            "difficulty": "easy",
            "tips": "",
            "scene_tags": [],
            "ingredient_items": [
                {"ingredient_id": tofu_ing.json()["id"], "ingredient_name": "嫩豆腐", "quantity": 1, "unit": "盒", "note": ""}
            ],
            "steps": [{"text": "煮熟", "summary": "煮熟", "key_points": []}],
            "media_ids": [],
        },
    )
    assert rec_resp.status_code == 201, rec_resp.text
    rec_id = rec_resp.json()["id"]
    rec_rv = rec_resp.json()["row_version"]
    del_rec = client.delete(f"/api/recipes/{rec_id}", params={"expected_row_version": rec_rv})
    assert del_rec.status_code == 204
    with SessionLocal() as db:
        assert _latest_activity(db, ids["family_id"], "Recipe", rec_id).action == ActivityAction.DELETE

    # 2. Delete food plan item -> ActivityAction.DELETE
    food_resp = client.post(
        "/api/foods",
        json={
            "name": "便当",
            "type": "takeout",
            "category": "简餐",
            "suitable_meal_types": ["lunch"],
            "flavor_tags": [],
            "scene_tags": [],
            "media_ids": [],
        },
    )
    food_id = food_resp.json()["id"]
    plan_resp = client.post(
        "/api/food-plan",
        json={"food_id": food_id, "plan_date": date.today().isoformat(), "meal_type": "lunch", "note": ""},
    )
    plan_id = plan_resp.json()["id"]
    plan_rv = plan_resp.json()["row_version"]
    del_plan = client.delete(f"/api/food-plan/{plan_id}", params={"expected_row_version": plan_rv})
    assert del_plan.status_code == 204
    with SessionLocal() as db:
        assert _latest_activity(db, ids["family_id"], "FoodPlanItem", plan_id).action == ActivityAction.DELETE

    # 3. Delete shopping list item -> ActivityAction.DELETE (while PATCH stays UPDATE)
    shop_resp = client.post(
        "/api/shopping-list",
        json={"title": "厨房纸", "quantity": 2, "unit": "卷", "reason": ""},
    )
    shop_id = shop_resp.json()["id"]
    shop_rv = shop_resp.json()["row_version"]
    patch_shop = client.patch(
        f"/api/shopping-list/{shop_id}",
        json={"done": True, "expected_row_version": shop_rv},
    )
    assert patch_shop.status_code == 200
    with SessionLocal() as db:
        assert _latest_activity(db, ids["family_id"], "ShoppingListItem", shop_id).action == ActivityAction.UPDATE
    del_shop = client.delete(
        f"/api/shopping-list/{shop_id}",
        params={"expected_row_version": patch_shop.json()["row_version"]},
    )
    assert del_shop.status_code == 204
    with SessionLocal() as db:
        assert _latest_activity(db, ids["family_id"], "ShoppingListItem", shop_id).action == ActivityAction.DELETE

    # 4. Delete food scene -> ActivityAction.DELETE
    scene_resp = client.post(
        "/api/food-scenes",
        json={"name": "宵夜档", "description": "", "image_prompt": "", "hidden": False, "custom": True, "sort_order": 1},
    )
    assert scene_resp.status_code == 201
    scene_id = scene_resp.json()["id"]
    del_scene = client.delete(f"/api/food-scenes/{scene_id}")
    assert del_scene.status_code == 204
    with SessionLocal() as db:
        assert _latest_activity(db, ids["family_id"], "FoodScene", scene_id).action == ActivityAction.DELETE

    # 5. Delete family model provider profile -> ActivityAction.DELETE
    keyring = decode_family_model_credential_keyring(
        active_key_id="test-key",
        keys_json=SecretStr(json.dumps({"test-key": base64.b64encode(b"t" * 32).decode("ascii")})),
    )
    cipher = FamilyModelCredentialCipher(keyring)
    with SessionLocal() as db:
        db.add(
            FamilyModelSettings(
                family_id=ids["family_id"],
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
        )
        db.flush()
        network_policy = ProviderNetworkPolicy(
            resolver=SimpleNamespace(resolve_all=lambda _host: ("93.184.216.34",)),
        )
        created_profile = create_provider_profile(
            db,
            CreateProviderProfileCommand(
                family_id=ids["family_id"],
                actor_user_id=ids["user_id"],
                idempotency_key="create-prof-del-audit-1",
                display_name="待删通道",
                adapter_kind="openai_compatible_http",
                auth_mode="api_key",
                api_base_url="https://api.example.com/v1",
                websocket_base_url=None,
                options={},
                api_key="sk-test-secret-key-12345",
            ),
            cipher=cipher,
            network_policy=network_policy,
        )
        db.commit()

        delete_provider_profile(
            db,
            DeleteProviderProfileCommand(
                family_id=ids["family_id"],
                actor_user_id=ids["user_id"],
                profile_id=created_profile.id,
                base_profile_version_number=created_profile.version_number,
                confirmation_name=created_profile.display_name,
                idempotency_key="del-prof-del-audit-1",
            ),
            cipher=cipher,
        )
        db.commit()
        assert (
            _latest_activity(db, ids["family_id"], "family_model_provider_profile", created_profile.id).action
            == ActivityAction.DELETE
        )


def test_all_four_compound_flows_emit_single_activity_highlight(
    audit_env: tuple[TestClient, sessionmaker[Session], dict[str, str]],
) -> None:
    client, SessionLocal, ids = audit_env

    food_resp = client.post(
        "/api/foods",
        json={
            "name": "沙拉碗",
            "type": "takeout",
            "category": "轻食",
            "suitable_meal_types": ["lunch"],
            "flavor_tags": [],
            "scene_tags": [],
            "media_ids": [],
        },
    )
    food_id = food_resp.json()["id"]

    # Flow 1: complete_food_plan_item -> emits ONLY 1 MEAL highlight (no duplicate MEAL_PLAN highlight)
    plan1 = client.post(
        "/api/food-plan",
        json={"food_id": food_id, "plan_date": date.today().isoformat(), "meal_type": "lunch", "note": ""},
    ).json()
    with SessionLocal() as db:
        _clear_highlights(db, ids["family_id"])

    comp1 = client.post(
        f"/api/food-plan/{plan1['id']}/complete",
        json={
            "expected_food_plan_item_row_version": plan1["row_version"],
            "participant_user_ids": [ids["user_id"]],
        },
    )
    assert comp1.status_code == 200, comp1.text
    with SessionLocal() as db:
        hl_list = _highlight_rows(db, ids["family_id"])
        assert len(hl_list) == 1
        assert hl_list[0].highlight_kind == ActivityHighlightKind.MEAL
        _clear_highlights(db, ids["family_id"])

    # Flow 2: record_meal completing a food_plan_item_id -> emits ONLY 1 MEAL highlight
    plan2 = client.post(
        "/api/food-plan",
        json={"food_id": food_id, "plan_date": date.today().isoformat(), "meal_type": "dinner", "note": ""},
    ).json()
    with SessionLocal() as db:
        _clear_highlights(db, ids["family_id"])

    rec_meal = client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "req-plan-single-hl",
            "date": date.today().isoformat(),
            "meal_type": "dinner",
            "target": {"kind": "new"},
            "participant_user_ids": [ids["user_id"]],
            "plan_item_completions": [
                {
                    "food_plan_item_id": plan2["id"],
                    "expected_food_plan_item_row_version": plan2["row_version"],
                }
            ],
            "entries": [{"food_id": food_id, "servings": 1}],
        },
    )
    assert rec_meal.status_code == 200, rec_meal.text
    with SessionLocal() as db:
        hl_list = _highlight_rows(db, ids["family_id"])
        assert len(hl_list) == 1
        assert hl_list[0].highlight_kind == ActivityHighlightKind.MEAL
        _clear_highlights(db, ids["family_id"])

    # Flow 3: AI execute_recipe_cook_draft emits 0 domain highlights (DraftCommitCoordinator emits the single AI highlight)
    veg_ing = client.post(
        "/api/ingredients",
        json={
            "name": "小白菜",
            "category": "蔬菜",
            "default_unit": "把",
            "default_storage": "冷藏",
            "default_expiry_mode": "none",
            "notes": "",
            "media_ids": [],
        },
    ).json()
    veg_inv = client.post(
        "/api/inventory",
        json={
            "ingredient_id": veg_ing["id"],
            "quantity": 2,
            "unit": "把",
            "status": "fresh",
            "purchase_date": date.today().isoformat(),
            "storage_location": "冷藏",
            "notes": "",
        },
    ).json()
    veg_latest = next(item for item in client.get("/api/ingredients").json() if item["id"] == veg_ing["id"])
    rec_resp3 = client.post(
        "/api/recipes",
        json={
            "title": "清炒小白菜",
            "servings": 2,
            "prep_minutes": 10,
            "difficulty": "easy",
            "tips": "",
            "scene_tags": [],
            "ingredient_items": [
                {
                    "ingredient_id": veg_ing["id"],
                    "ingredient_name": "小白菜",
                    "quantity": 1,
                    "unit": "把",
                    "note": "",
                }
            ],
            "steps": [{"text": "翻炒", "summary": "翻炒", "key_points": []}],
            "media_ids": [],
        },
    )
    assert rec_resp3.status_code == 201, rec_resp3.text
    rec = rec_resp3.json()
    with SessionLocal() as db:
        _clear_highlights(db, ids["family_id"])
        tool_ctx = ToolContext(
            db=db,
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            conversation_id="conv-cook-hl",
            run_id="run-cook-hl",
            generation_contracts=frozenset({"recipe_cook_operation.v2"}),
        )
        draft_res = recipe_create_cook_draft(
            tool_ctx,
            {
                "draft": {
                    "recipeId": rec["id"],
                    "servings": 2,
                    "date": date.today().isoformat(),
                    "mealType": "dinner",
                    "participantUserIds": [ids["user_id"]],
                }
            },
        )
        execute_recipe_cook_draft(
            db,
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            payload=draft_res["draft"],
            operation_idempotency_key="ai-cook-single-hl",
        )
        db.commit()
        assert len(_highlight_rows(db, ids["family_id"])) == 0

    # Flow 4: AI simple meal ledger emits 0 domain highlights (DraftCommitCoordinator emits the single AI highlight)
    with SessionLocal() as db:
        food_obj = db.get(Food, food_id)
        assert food_obj is not None
        now = utcnow()
        ctx = DraftExecuteContext(
            db=db,
            draft_type="meal_log",
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            operation_idempotency_key="ai-simple-meal-hl-1",
            conversation_id="conv-simple-meal-hl",
            committed_at=now,
            revertible_until=now + timedelta(minutes=10),
            payload={
                "draftType": "meal_log",
                "schemaVersion": "meal_log_operation.v1",
                "action": "create",
                "payload": {
                    "date": date.today().isoformat(),
                    "mealType": "lunch",
                    "participantUserIds": [ids["user_id"]],
                    "foods": [
                        {
                            "foodId": food_obj.id,
                            "name": food_obj.name,
                            "foodType": food_obj.type,
                            "servings": 1,
                            "note": "",
                            "rating": None,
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
        )
        receipt = execute_meal_log_draft_receipt(ctx)
        db.commit()
        assert receipt.entity_ids
        assert len(_highlight_rows(db, ids["family_id"])) == 0
