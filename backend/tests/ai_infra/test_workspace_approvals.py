from typing import Any

from ._support import *
from app.core.enums import ActivityHighlightKind
from app.services.ai_operations.approval_requests import create_ai_draft_approval
from app.services.ai_operations.artifacts import build_operation_result_entities
from app.ai.workflows.runner_support.run_summary import record_approval_outcome_summary
from sqlalchemy import event


def _highlight_meal_plan_payload(*, suffix: str) -> dict[str, Any]:
    return {
        "draftType": "meal_plan",
        "schemaVersion": "meal_plan_operation.v1",
        "operations": [
            {
                "action": "create",
                "payload": {
                    "date": date.today().isoformat(),
                    "mealType": "dinner",
                    "title": "番茄小炒",
                    "foodId": "food-tomato",
                    "reason": f"高亮原子性测试 {suffix}",
                },
            }
        ],
    }


class AIWorkspaceApprovalsTestCase(AIAgentInfraTestCase):
        def test_meal_log_composition_approval_uses_dedicated_copy_and_immutable_inventory_policy(self) -> None:
            from app.services.ai_operations.draft_specs.planning import (
                _approval_config_for_meal_log,
                _validate_meal_log_approval_value,
            )

            original = {
                "draftType": "meal_log",
                "schemaVersion": "meal_log_operation.v1",
                "action": "update_composition",
                "targetId": "meal-log-1",
                "expectedRowVersion": 3,
                "before": {"foods": []},
                "payload": {"foods": [], "inventoryAdjustment": "none"},
            }
            config = _approval_config_for_meal_log(original)
            self.assertEqual(config["approval_type"], "meal_log.update_composition")
            self.assertIn("不会补回", config["instruction"])

            submitted = json.loads(json.dumps(original))
            submitted["payload"]["inventoryAdjustment"] = "recalculate"
            with self.assertRaisesRegex(ValueError, "历史库存"):
                _validate_meal_log_approval_value(original, submitted)

        def test_ingredient_transition_approval_uses_dedicated_copy_and_immutable_boundaries(self) -> None:
            from app.services.ai_operations.draft_specs.profiles import (
                _approval_config_for_ingredient_profile,
                _validate_ingredient_profile_approval_value,
            )

            original = {
                "draftType": "ingredient_profile",
                "schemaVersion": "ingredient_profile_operation.v1",
                "operations": [
                    {
                        "operationId": "op-transition-copy",
                        "action": "transition_tracking_mode",
                        "targetId": "ingredient-1",
                        "expectedRowVersion": 3,
                        "before": {"quantity_tracking_mode": "track_quantity"},
                        "payload": {
                            "target_mode": "not_track_quantity",
                            "expected_ingredient_row_version": 3,
                            "expected_state_row_version": None,
                            "observed_batches": [
                                {"inventory_item_id": "inventory-1", "expected_row_version": 2}
                            ],
                            "presence_resolution": {
                                "availability_level": "sufficient",
                                "inventory_status": "fresh",
                                "storage_location": "冷藏",
                            },
                            "exact_resolution": None,
                        },
                    }
                ],
            }
            config = _approval_config_for_ingredient_profile(original)
            self.assertEqual(config["approval_type"], "ingredient.transition_tracking_mode")

            submitted = json.loads(json.dumps(original))
            submitted["operations"][0]["payload"]["observed_batches"][0]["expected_row_version"] = 4
            with self.assertRaisesRegex(ValueError, "并发边界"):
                _validate_ingredient_profile_approval_value(original, submitted)

        def test_operation_list_approval_cannot_change_operation_id(self) -> None:
            original = {
                "draftType": "meal_plan",
                "schemaVersion": "meal_plan_operation.v1",
                "operations": [
                    {
                        "operationId": "operation-original",
                        "action": "set_status",
                        "targetId": "plan-1",
                        "expectedRowVersion": 1,
                        "payload": {"status": "cooked"},
                    }
                ],
            }
            submitted = json.loads(json.dumps(original))
            submitted["operations"][0]["operationId"] = "operation-tampered"

            with self.assertRaisesRegex(ValueError, "操作标识"):
                draft_operation_registry.validate_approval_value("meal_plan", original, submitted)

        def test_progressive_draft_persists_typed_continuation_metadata(self) -> None:
            continuation = {
                "workflowId": "workflow-recipe-1",
                "stepKey": "ingredient-1",
                "reasonCode": "missing_ingredient",
                "nextSkillKey": "ingredient_profile",
                "resumeSkillKey": "recipe_draft",
                "requiredDraftType": "ingredient_profile",
                "stateSchema": "recipe_missing_ingredient.v1",
                "state": {
                    "recipeTitle": "番茄鸡蛋面",
                    "currentIngredient": "碱水面",
                    "pendingIngredientNames": ["碱水面"],
                    "completedIngredientIds": [],
                },
                "status": "pending",
                "version": 1,
            }
            with self.SessionLocal() as db:
                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="补齐菜谱缺失食材",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-continuation-metadata",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()

                draft, _approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "ingredient_profile",
                        "payload": {
                            "draftType": "ingredient_profile",
                            "schemaVersion": "ingredient_profile_operation.v1",
                            "operations": [
                                {
                                    "operationId": "op-alkali-noodle",
                                    "action": "create",
                                    "payload": {
                                        "name": "碱水面",
                                        "category": "主食",
                                        "default_unit": "克",
                                        "unit_conversions": [],
                                        "default_storage": "常温",
                                        "default_expiry_mode": "none",
                                        "notes": "",
                                        "media_ids": [],
                                    },
                                }
                            ],
                        },
                        "tool": "ingredient_profile.create_draft",
                        "continuation": continuation,
                    },
                )

            self.assertEqual(draft.ai_metadata["continuation"], continuation)

        def test_approval_decision_lock_timeout_returns_conflict(self) -> None:
            from sqlalchemy.exc import OperationalError

            from app.services.ai_contracts.errors import AIConflictError
            from app.services.ai_operations.approval_decisions import apply_ai_approval_decision

            db = MagicMock()
            db.scalar.side_effect = [
                object(),
                OperationalError(
                    "SELECT ai_approval_requests FOR UPDATE",
                    {},
                    Exception(1205, "Lock wait timeout exceeded; try restarting transaction"),
                ),
            ]

            with self.assertRaisesRegex(AIConflictError, "确认请求正在处理"):
                apply_ai_approval_decision(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conversation-lock",
                    approval_id="approval-lock",
                    decision="approved",
                    draft_version=1,
                    values={},
                    resolve_user_id=lambda value: value,
                )

        def test_approval_decision_api_returns_conflict_for_locked_approval(self) -> None:
            from app.services.ai_contracts.errors import AIConflictError

            with patch(
                "app.ai.workspace_service.AIApplicationService.decide_approval",
                side_effect=AIConflictError("确认请求正在处理，请稍后刷新或重试"),
            ):
                response = self.client.post(
                    "/api/ai/conversations/conversation-lock/approvals/approval-lock/decision",
                    json={"decision": "approved", "draft_version": 1, "values": {}},
                )

            self.assertEqual(response.status_code, 409, response.text)
            self.assertIn("确认请求正在处理", response.json()["detail"])

        def test_ai_workspace_recipe_draft_approval_creates_recipe_after_decision(self) -> None:
            with self.SessionLocal() as db:
                configure_family_image_generation(
                    db,
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                )
                self._add_egg_ingredient(db)
                db.add(
                    Ingredient(
                        id="ingredient-noodle",
                        family_id=self.family.id,
                        name="面条",
                        category="主食",
                        default_unit="克",
                        unit_conversions=[],
                        default_storage="常温",
                        default_expiry_mode=IngredientExpiryMode.NONE,
                        notes="",
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    )
                )
                db.commit()
            provider = FakeChatProvider(
                """
                {
                  "title": "番茄鸡蛋面",
                  "servings": 2,
                  "prep_minutes": 20,
                  "difficulty": "easy",
                  "ingredient_items": [
                    {"ingredient_id": "ingredient-tomato", "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": "切块"},
                    {"ingredient_id": "ingredient-egg", "ingredient_name": "鸡蛋", "quantity": 2, "unit": "个", "note": "打散"},
                    {"ingredient_id": "ingredient-noodle", "ingredient_name": "面条", "quantity": 200, "unit": "克", "note": "提前备好"}
                  ],
                  "steps": [
                    {"title": "备菜", "text": "番茄洗净后处理 5 分钟，切成 2 厘米块，鸡蛋打到没有透明蛋清。面条提前称好，葱花和调味料放在手边，方便后续连续操作。", "icon": "bowl", "summary": "处理食材", "estimated_minutes": 5, "tip": "番茄切均匀。", "key_points": ["番茄切块", "鸡蛋打散"]},
                    {"title": "炒汤底", "text": "锅中放少量油，中火加热 30 秒后倒入蛋液炒到刚凝固盛出。继续用中火炒番茄 3 分钟，看到出汁变软后加入热水煮沸。", "icon": "pan", "summary": "炒出汤底", "estimated_minutes": 8, "tip": "番茄要炒出汁。", "key_points": ["中火", "炒出汁"]},
                    {"title": "煮面收尾", "text": "汤汁沸腾后下面条煮 5 分钟，保持微沸并不时搅动防止粘连。面条变软熟透后倒回鸡蛋，加盐调味，确认汤汁冒泡后出锅。", "icon": "plate", "summary": "煮熟装盘", "estimated_minutes": 7, "tip": "出锅前尝味。", "key_points": ["煮熟", "尝味"]}
                  ],
                  "tips": "少油少盐，适合晚餐。",
                  "scene_tags": ["家常菜", "快手菜"]
                }
                """
            )
            with patch_ai_workspace_provider(provider):
                response = self.client.post(
                    "/api/ai/chat",
                    json={"message": "帮我生成一份番茄鸡蛋面的菜谱，2 人份。", "quick_task": "recipe_draft"},
                )
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            self.assertEqual(data["run"]["agent_key"], "workspace_orchestrator")
            self.assertEqual(data["run"]["intent"], "recipe_draft")
            self.assertEqual(len(data["included"]["drafts"]), 1)
            self.assertEqual(len(data["included"]["approvals"]), 1)
            approval = data["included"]["approvals"][0]
            draft = data["included"]["drafts"][0]
            self.assertEqual(approval["status"], "pending")
            self.assertEqual(draft["status"], "pending_confirmation")
            self.assertIsNone((draft["payload"].get("payload") or {}).get("pending_image_job_id"))

            with self.SessionLocal() as db:
                self.assertEqual(db.query(Recipe).count(), 0)
                self.assertEqual(db.query(AITaskDraft).count(), 1)
                self.assertEqual(db.query(AIApprovalRequest).count(), 1)
                self.assertEqual(db.query(AIImageGenerationJob).count(), 0)
                run = db.get(AIAgentRun, data["run"]["id"])
                self.assertIsNotNone(run)
                assert run is not None
                self.assertIn("recipe.create_draft", [item["name"] for item in run.tool_calls])

            pending_response = self.client.get(f"/api/ai/conversations/{data['conversation_id']}/approvals/pending")
            self.assertEqual(pending_response.status_code, 200, pending_response.text)
            self.assertEqual(pending_response.json()[0]["id"], approval["id"])

            other_user, other_membership = self.create_family_member()
            with self.SessionLocal() as db:
                conversation = db.get(AIConversation, data["conversation_id"])
                assert conversation is not None
                conversation.visibility = AIConversationVisibility.FAMILY
                db.commit()
            self.authenticate_as(other_user.id, other_membership.id)

            recipe_payload = draft["payload"]
            recipe_payload["payload"]["title"] = "番茄鸡蛋面（确认版）"
            decision_response = self.client.post(
                f"/api/ai/conversations/{data['conversation_id']}/approvals/{approval['id']}/decision",
                json={
                    "decision": "approved",
                    "draft_version": draft["version"],
                    "values": {"draft": recipe_payload},
                },
            )
            self.assertEqual(decision_response.status_code, 200, decision_response.text)
            decision_data = decision_response.json()
            self.assertEqual(decision_data["approval"]["status"], "approved")
            self.assertEqual(decision_data["draft"]["status"], "executed")
            self.assertEqual(decision_data["operation"]["status"], "completed")
            self.assertEqual(decision_data["business_entity"]["title"], "番茄鸡蛋面（确认版）")
            with self.SessionLocal() as db:
                stored_approval = db.get(AIApprovalRequest, approval["id"])
                assert stored_approval is not None
                self.assertEqual(stored_approval.updated_by, other_user.id)

            repeat_response = self.client.post(
                f"/api/ai/conversations/{data['conversation_id']}/approvals/{approval['id']}/decision",
                json={
                    "decision": "approved",
                    "draft_version": draft["version"],
                    "values": {"draft": recipe_payload},
                },
            )
            self.assertEqual(repeat_response.status_code, 409, repeat_response.text)
            with self.SessionLocal() as db:
                self.assertEqual(db.query(Recipe).count(), 1)
                self.assertEqual(db.query(AIOperation).count(), 1)
                recipe_id = decision_data["business_entity"]["id"]
                image_job = db.scalar(
                    select(AIImageGenerationJob).where(
                        AIImageGenerationJob.family_id == self.family.id,
                        AIImageGenerationJob.target_entity_type == "recipe",
                        AIImageGenerationJob.target_entity_id == recipe_id,
                    )
                )
                self.assertIsNotNone(image_job)
                assert image_job is not None
                self.assertEqual(image_job.status, "queued")
                self.assertEqual(image_job.bind_status, "pending")
                self.assertEqual(image_job.request_payload["entity_type"], "recipe")
                self.assertEqual(image_job.request_payload["title"], "番茄鸡蛋面（确认版）")
                self.assertIn("番茄", image_job.request_payload["ingredient_names"])

        def test_ai_workspace_recipe_approval_rejects_unresolved_ingredients_before_commit(self) -> None:
            payload = {
                "draftType": "recipe",
                "schemaVersion": "recipe_operation.v1",
                "action": "create",
                "payload": {
                    "title": "番茄鸡蛋面",
                    "servings": 2,
                    "prep_minutes": 20,
                    "difficulty": "easy",
                    "ingredient_items": [
                        {"ingredient_id": "ingredient-tomato", "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": "切块"},
                        {"ingredient_id": None, "ingredient_name": "面条", "quantity": 200, "unit": "克", "note": "提前备好"},
                    ],
                    "steps": [
                        {"title": "备菜", "text": "番茄切块，面条称好备用。", "icon": "bowl", "summary": "处理食材", "estimated_minutes": 5, "tip": "", "key_points": []},
                        {"title": "煮面", "text": "番茄炒出汁后加水煮开，下面条煮熟。", "icon": "pan", "summary": "煮熟", "estimated_minutes": 10, "tip": "", "key_points": []},
                    ],
                    "tips": "",
                    "scene_tags": [],
                },
            }
            with self.SessionLocal() as db:
                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="创建一份番茄鸡蛋面",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-unresolved-recipe",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = create_ai_draft_approval(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_type="recipe",
                    schema_version="recipe_operation.v1",
                    payload=payload,
                    preview_summary="创建菜谱 · 番茄鸡蛋面",
                )
                db.commit()

            decision_response = self.client.post(
                f"/api/ai/conversations/{approval.conversation_id}/approvals/{approval.id}/decision",
                json={
                    "decision": "approved",
                    "draft_version": draft.version,
                    "values": {"draft": payload},
                },
            )
            self.assertEqual(decision_response.status_code, 409, decision_response.text)
            self.assertIn("未解析的食材", decision_response.json()["detail"])
            with self.SessionLocal() as db:
                self.assertEqual(db.query(Recipe).count(), 0)

        def test_ai_workspace_approval_rejects_stale_draft_version(self) -> None:
            provider = FakeChatProvider(
                """
                {
                  "title": "番茄小炒",
                  "servings": 2,
                  "prep_minutes": 18,
                  "difficulty": "easy",
                  "ingredient_items": [{"ingredient_id": "ingredient-tomato", "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": "切块"}],
                  "steps": [
                    {"title": "备菜", "text": "番茄洗净后处理 5 分钟，切成均匀小块并沥干到表面没有透明水膜。调味料提前放好，这样下锅后可以连续操作，避免中途停顿导致受热不均。", "icon": "bowl", "summary": "备菜", "estimated_minutes": 5, "tip": "切块一致。", "key_points": ["切块"]},
                    {"title": "翻炒", "text": "锅中少油中火加热 30 秒，倒入番茄翻炒 3 分钟。看到番茄变软出汁后加入少量水，保持冒泡继续煮 5 分钟。", "icon": "pan", "summary": "炒软", "estimated_minutes": 8, "tip": "保持中火。", "key_points": ["中火"]},
                    {"title": "收尾", "text": "汤汁略微浓稠后加盐调味，再继续翻炒 1 分钟。确认番茄软烂且汤汁冒泡后关火装盘。", "icon": "plate", "summary": "装盘", "estimated_minutes": 5, "tip": "先少量盐。", "key_points": ["尝味"]}
                  ],
                  "tips": "清淡少油。",
                  "scene_tags": ["家常菜"]
                }
                """
            )
            with patch_ai_workspace_provider(provider):
                response = self.client.post(
                    "/api/ai/chat",
                    json={"message": "帮我生成一份番茄小炒的菜谱", "quick_task": "recipe_draft"},
                )
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            approval = data["included"]["approvals"][0]
            draft = data["included"]["drafts"][0]
            stale_response = self.client.post(
                f"/api/ai/conversations/{data['conversation_id']}/approvals/{approval['id']}/decision",
                json={
                    "decision": "approved",
                    "draft_version": draft["version"] + 1,
                    "values": {"draft": draft["payload"]},
                },
            )
            self.assertEqual(stale_response.status_code, 409, stale_response.text)
            self.assertIn("草稿已更新", stale_response.json()["detail"])

        def test_ai_workspace_operation_failure_returns_recoverable_state(self) -> None:
            provider = FakeChatProvider(
                """
                {
                  "title": "番茄汤",
                  "servings": 2,
                  "prep_minutes": 18,
                  "difficulty": "easy",
                  "ingredient_items": [{"ingredient_id": "ingredient-tomato", "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": "切块"}],
                  "steps": [
                    {"title": "备菜", "text": "番茄洗净后处理 5 分钟，切成均匀小块并沥干到表面没有透明水膜。调味料提前放好，这样下锅后可以连续操作，避免中途停顿导致受热不均。", "icon": "bowl", "summary": "备菜", "estimated_minutes": 5, "tip": "切块一致。", "key_points": ["切块"]},
                    {"title": "煮汤", "text": "锅中少油中火加热 30 秒，倒入番茄翻炒 3 分钟。看到番茄变软出汁后加入热水，保持冒泡继续煮 8 分钟。", "icon": "pan", "summary": "煮汤", "estimated_minutes": 8, "tip": "保持中火。", "key_points": ["出汁"]},
                    {"title": "调味", "text": "汤汁沸腾且略微浓稠后加盐调味，再继续煮 1 分钟。确认番茄软烂且汤汁冒泡后关火装碗。", "icon": "plate", "summary": "装碗", "estimated_minutes": 5, "tip": "先少量盐。", "key_points": ["尝味"]}
                  ],
                  "tips": "清淡少油。",
                  "scene_tags": ["家常菜"]
                }
                """
            )
            with patch_ai_workspace_provider(provider):
                response = self.client.post(
                    "/api/ai/chat",
                    json={"message": "帮我生成一份番茄汤的菜谱", "quick_task": "recipe_draft"},
                )
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            approval = data["included"]["approvals"][0]
            draft = data["included"]["drafts"][0]

            with patch("app.services.recipe_writes.ensure_food_for_recipe", side_effect=RuntimeError("sync failed")):
                decision_response = self.client.post(
                    f"/api/ai/conversations/{data['conversation_id']}/approvals/{approval['id']}/decision",
                    json={
                        "decision": "approved",
                        "draft_version": draft["version"],
                        "values": {"draft": draft["payload"]},
                    },
                )
            self.assertEqual(decision_response.status_code, 200, decision_response.text)
            decision_data = decision_response.json()
            self.assertEqual(decision_data["approval"]["status"], "pending")
            self.assertEqual(decision_data["approval"]["approval_type"], "recipe.create.retry")
            self.assertEqual(decision_data["draft"]["status"], "pending_retry")
            self.assertEqual(decision_data["operation"]["status"], "failed")
            self.assertEqual(
                decision_data["operation"]["error_message"],
                "操作未能完成，请稍后重新生成草稿",
            )
            self.assertEqual(decision_data["operation"]["error_code"], "draft_commit_domain_failed")
            pending_response = self.client.get(f"/api/ai/conversations/{data['conversation_id']}/approvals/pending")
            self.assertEqual(pending_response.status_code, 200, pending_response.text)
            self.assertEqual(pending_response.json()[0]["id"], decision_data["approval"]["id"])
            with self.SessionLocal() as db:
                self.assertEqual(db.query(Recipe).count(), 0)
                self.assertEqual(db.query(AIOperation).count(), 1)
                self.assertEqual(db.query(AIApprovalRequest).count(), 2)

        def test_ai_workspace_reject_does_not_validate_broken_recipe_payload(self) -> None:
            provider = FakeChatProvider(
                """
                {
                  "title": "番茄汤",
                  "servings": 2,
                  "prep_minutes": 18,
                  "difficulty": "easy",
                  "ingredient_items": [{"ingredient_id": "ingredient-tomato", "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": "切块"}],
                  "steps": [
                    {"title": "备菜", "text": "番茄洗净后处理 5 分钟，切成均匀小块并沥干到表面没有透明水膜。调味料提前放好，这样下锅后可以连续操作，避免中途停顿导致受热不均。", "icon": "bowl", "summary": "备菜", "estimated_minutes": 5, "tip": "切块一致。", "key_points": ["切块"]},
                    {"title": "煮汤", "text": "锅中少油中火加热 30 秒，倒入番茄翻炒 3 分钟。看到番茄变软出汁后加入热水，保持冒泡继续煮 8 分钟。", "icon": "pan", "summary": "煮汤", "estimated_minutes": 8, "tip": "保持中火。", "key_points": ["出汁"]},
                    {"title": "调味", "text": "汤汁沸腾且略微浓稠后加盐调味，再继续煮 1 分钟。确认番茄软烂且汤汁冒泡后关火装碗。", "icon": "plate", "summary": "装碗", "estimated_minutes": 5, "tip": "先少量盐。", "key_points": ["尝味"]}
                  ],
                  "tips": "清淡少油。",
                  "scene_tags": ["家常菜"]
                }
                """
            )
            with patch_ai_workspace_provider(provider):
                response = self.client.post(
                    "/api/ai/chat",
                    json={"message": "帮我生成一份番茄汤的菜谱", "quick_task": "recipe_draft"},
                )
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            approval = data["included"]["approvals"][0]
            draft = data["included"]["drafts"][0]
            reject_response = self.client.post(
                f"/api/ai/conversations/{data['conversation_id']}/approvals/{approval['id']}/decision",
                json={
                    "decision": "rejected",
                    "draft_version": draft["version"],
                    "values": {"draft": {"title": ""}},
                },
            )
            self.assertEqual(reject_response.status_code, 200, reject_response.text)
            reject_data = reject_response.json()
            self.assertEqual(reject_data["approval"]["status"], "rejected")
            self.assertEqual(reject_data["draft"]["status"], "rejected")

        def test_recipe_update_operation_updates_existing_recipe(self) -> None:
            with self.SessionLocal() as db:
                recipe = Recipe(
                    id="recipe-update-target",
                    family_id=self.family.id,
                    title="原始番茄炒蛋",
                    servings=2,
                    prep_minutes=15,
                    difficulty=Difficulty.EASY,
                    tips="原始提示",
                    scene_tags=["家常菜"],
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(recipe)
                db.flush()
                db.add(
                    RecipeIngredient(
                        id="recipe-update-ingredient",
                        recipe_id=recipe.id,
                        ingredient_id="ingredient-tomato",
                        ingredient_name="番茄",
                        quantity=2,
                        unit="个",
                        note="切块",
                        sort_order=0,
                    )
                )
                db.add(
                    Food(
                        id="food-update-target",
                        family_id=self.family.id,
                        name="原始番茄炒蛋",
                        type=FoodType.SELF_MADE,
                        category="家常菜",
                        flavor_tags=[],
                        scene_tags=["家常菜"],
                        suitable_meal_types=["dinner"],
                        source_name="自家菜谱",
                        purchase_source="",
                        scene="晚餐",
                        notes="",
                        routine_note="",
                        recipe_id=recipe.id,
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    )
                )
                db.flush()

                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="更新番茄炒蛋菜谱",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-recipe-update",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "recipe",
                        "payload": {
                            "draftType": "recipe",
                            "schemaVersion": "recipe_operation.v1",
                            "action": "update",
                            "targetId": recipe.id,
                            "expectedRowVersion": int(recipe.row_version),
                            "payload": {
                                "title": "升级版番茄炒蛋",
                                "servings": 3,
                                "prep_minutes": 18,
                                "difficulty": "easy",
                                "ingredient_items": [
                                    {"ingredient_id": "ingredient-tomato", "ingredient_name": "番茄", "quantity": 3, "unit": "个", "note": "切块"},
                                ],
                                "steps": [
                                    {"title": "备菜", "text": "番茄切块。", "icon": "bowl", "summary": "备菜", "estimated_minutes": 5, "tip": "", "key_points": []},
                                    {"title": "翻炒", "text": "快速翻炒。", "icon": "pan", "summary": "翻炒", "estimated_minutes": 8, "tip": "", "key_points": []},
                                ],
                                "tips": "加一点糖提鲜",
                                "scene_tags": ["家常菜", "快手菜"],
                                "media_ids": [],
                            },
                        },
                    },
                )
                self.assertEqual(approval.approval_type, "recipe.update")
                result = service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values=approval.initial_values,
                )
                self.assertEqual(result["operation"]["business_entity_type"], "Recipe")
                db.refresh(recipe)
                self.assertEqual(recipe.title, "升级版番茄炒蛋")
                self.assertEqual(recipe.servings, 3)
                self.assertEqual(recipe.tips, "加一点糖提鲜")

        def test_recipe_delete_operation_removes_recipe_and_linked_food(self) -> None:
            with self.SessionLocal() as db:
                recipe = Recipe(
                    id="recipe-delete-target",
                    family_id=self.family.id,
                    title="待删除菜谱",
                    servings=2,
                    prep_minutes=15,
                    difficulty=Difficulty.EASY,
                    tips="原始提示",
                    scene_tags=["家常菜"],
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(recipe)
                db.flush()
                food = Food(
                    id="food-delete-target",
                    family_id=self.family.id,
                    name="待删除家常菜",
                    type=FoodType.SELF_MADE,
                    category="家常菜",
                    flavor_tags=[],
                    scene_tags=["家常菜"],
                    suitable_meal_types=["dinner"],
                    source_name="自家菜谱",
                    purchase_source="",
                    scene="晚餐",
                    notes="",
                    routine_note="",
                    recipe_id=recipe.id,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(food)
                db.flush()
                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="删除待删除菜谱",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-recipe-delete",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "recipe",
                        "payload": {
                            "draftType": "recipe",
                            "schemaVersion": "recipe_operation.v1",
                            "action": "delete",
                            "targetId": recipe.id,
                            "expectedRowVersion": int(recipe.row_version),
                            "payload": {"reason": "不再需要"},
                        },
                    },
                )
                self.assertEqual(approval.approval_type, "recipe.delete")
                result = service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values=approval.initial_values,
                )
                self.assertTrue(result["business_entity"]["deleted"])
                self.assertIsNone(db.get(Recipe, recipe.id))
                self.assertIsNone(db.get(Food, food.id))

        def test_recipe_delete_operation_blocks_when_history_referenced(self) -> None:
            with self.SessionLocal() as db:
                recipe = Recipe(
                    id="recipe-delete-history-target",
                    family_id=self.family.id,
                    title="有历史菜谱",
                    servings=2,
                    prep_minutes=15,
                    difficulty=Difficulty.EASY,
                    tips="原始提示",
                    scene_tags=["家常菜"],
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(recipe)
                db.flush()
                food = Food(
                    id="food-delete-history-target",
                    family_id=self.family.id,
                    name="有历史家常菜",
                    type=FoodType.SELF_MADE,
                    category="家常菜",
                    flavor_tags=[],
                    scene_tags=["家常菜"],
                    suitable_meal_types=["dinner"],
                    source_name="自家菜谱",
                    purchase_source="",
                    scene="晚餐",
                    notes="",
                    routine_note="",
                    recipe_id=recipe.id,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(food)
                db.flush()
                meal_log = MealLog(
                    id="meal-delete-history-linked-food",
                    family_id=self.family.id,
                    date=date.today(),
                    meal_type=MealType.DINNER,
                    participant_user_ids=[self.user.id],
                    notes="引用同步食物",
                    mood="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(meal_log)
                db.flush()
                meal_food = MealLogFood(
                    id="meal-food-delete-history-linked-food",
                    meal_log_id=meal_log.id,
                    food_id=food.id,
                    servings=Decimal("1"),
                    note="",
                )
                db.add(meal_food)
                db.flush()
                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="删除有历史菜谱",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-recipe-delete-history",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "recipe",
                        "payload": {
                            "draftType": "recipe",
                            "schemaVersion": "recipe_operation.v1",
                            "action": "delete",
                            "targetId": recipe.id,
                            "expectedRowVersion": int(recipe.row_version),
                            "payload": {"reason": "不再需要"},
                        },
                    },
                )
                self.assertEqual(approval.approval_type, "recipe.delete")
                original_approval_id = approval.id
                original_draft_version = draft.version
                result = service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values=approval.initial_values,
                )
                self.assertIsNone(result["business_entity"])
                self.assertEqual(result["operation"]["status"], "failed")
                self.assertEqual(
                    result["operation"]["error_message"],
                    "目标状态已变化，请刷新后重新生成草稿",
                )
                self.assertEqual(result["operation"]["error_code"], "draft_commit_domain_conflict")
                self.assertEqual(result["draft"]["status"], "execution_failed")
                self.assertEqual(result["approval"]["id"], original_approval_id)
                self.assertEqual(result["approval"]["status"], "approved")
                self.assertFalse(result["approval"]["approval_type"].endswith(".retry"))
                self.assertIs(result["result_part"]["card"]["data"]["canRetryOriginal"], False)
                self.assertEqual(
                    result["result_part"]["card"]["data"]["errorCode"],
                    "draft_commit_domain_conflict",
                )
                self.assertIsNotNone(db.get(Recipe, recipe.id))
                self.assertIsNotNone(db.get(Food, food.id))
                self.assertIsNotNone(db.get(MealLog, meal_log.id))
                self.assertIsNotNone(db.get(MealLogFood, meal_food.id))
                refreshed_draft = db.get(AITaskDraft, draft.id)
                assert refreshed_draft is not None
                self.assertEqual(refreshed_draft.version, original_draft_version)

        def test_recipe_cook_draft_deducts_inventory_and_completes_plan(self) -> None:
            with self.SessionLocal() as db:
                recipe = Recipe(
                    id="recipe-cook-target",
                    family_id=self.family.id,
                    title="番茄快炒",
                    servings=2,
                    prep_minutes=12,
                    difficulty=Difficulty.EASY,
                    tips="",
                    scene_tags=["家常菜"],
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(recipe)
                db.flush()
                db.add(
                    RecipeIngredient(
                        id="recipe-cook-ingredient",
                        recipe_id=recipe.id,
                        ingredient_id="ingredient-tomato",
                        ingredient_name="番茄",
                        quantity=2,
                        unit="个",
                        note="切块",
                        sort_order=0,
                    )
                )
                food = Food(
                    id="food-cook-target",
                    family_id=self.family.id,
                    name="番茄快炒",
                    type=FoodType.SELF_MADE,
                    category="家常菜",
                    flavor_tags=[],
                    scene_tags=["家常菜"],
                    suitable_meal_types=["dinner"],
                    source_name="自家菜谱",
                    purchase_source="",
                    scene="晚餐",
                    notes="",
                    routine_note="",
                    recipe_id=recipe.id,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(food)
                db.flush()
                plan_item = FoodPlanItem(
                    id="plan-cook-target",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    food_id=food.id,
                    plan_date=date.today(),
                    meal_type=MealType.DINNER,
                    note="今晚做掉",
                    status="planned",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(plan_item)
                db.flush()

                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="做掉今晚这份番茄快炒",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-recipe-cook",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "recipe_cook",
                        "payload": {
                            "draftType": "recipe_cook",
                            "schemaVersion": "recipe_cook_operation.v2",
                            "recipeId": recipe.id,
                            "servings": 2,
                            "date": date.today().isoformat(),
                            "mealType": "dinner",
                            "planItemId": plan_item.id,
                            "notes": "AI 做菜测试",
                            "resultNote": "顺利完成",
                            "adjustments": "无调整",
                        },
                    },
                )
                self.assertEqual(approval.approval_type, "recipe.cook")
                result = service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values=approval.initial_values,
                )
                self.assertEqual(result["operation"]["business_entity_type"], "RecipeCookLog")
                inventory_item = db.get(InventoryItem, "inventory-tomato")
                assert inventory_item is not None
                self.assertEqual(inventory_item.consumed_quantity, Decimal("2"))
                db.refresh(plan_item)
                self.assertEqual(plan_item.status, "cooked")
                self.assertIsNotNone(plan_item.meal_log_id)
                cook_log = db.scalar(select(RecipeCookLog).where(RecipeCookLog.recipe_id == recipe.id))
                self.assertIsNotNone(cook_log)
                meal_log = db.scalar(select(MealLog).where(MealLog.id == plan_item.meal_log_id))
                self.assertIsNotNone(meal_log)

        def test_recipe_cook_tool_accepts_minimal_draft_and_recomputes_preview(self) -> None:
            with self.SessionLocal() as db:
                recipe = Recipe(
                    id="recipe-cook-tool-minimal",
                    family_id=self.family.id,
                    title="番茄快炒工具测试",
                    servings=2,
                    prep_minutes=12,
                    difficulty=Difficulty.EASY,
                    tips="",
                    scene_tags=["家常菜"],
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(recipe)
                db.flush()
                db.add(
                    RecipeIngredient(
                        id="recipe-cook-tool-minimal-ingredient",
                        recipe_id=recipe.id,
                        ingredient_id="ingredient-tomato",
                        ingredient_name="番茄",
                        quantity=2,
                        unit="个",
                        note="切块",
                        sort_order=0,
                    )
                )
                db.flush()

                executor = ToolExecutor(
                    build_workspace_tool_registry(),
                    ToolContext(
                        db=db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        conversation_id=None,
                        run_id=None,
                        generation_contracts=frozenset({"recipe_cook_operation.v2"}),
                    ),
                    allowed_tools={"recipe.create_cook_draft"},
                    allowed_side_effects={"draft"},
                )
                result = executor.call(
                    "recipe.create_cook_draft",
                    {
                        "draft": {
                            "draftType": "recipe_cook",
                            "schemaVersion": "recipe_cook_operation.v2",
                            "recipeId": recipe.id,
                            "servings": 1,
                            "date": date.today().isoformat(),
                            "mealType": "dinner",
                        }
                    },
                )

                draft = result["draft"]
                self.assertEqual(draft["recipeId"], recipe.id)
                self.assertEqual(draft["title"], recipe.title)
                self.assertEqual(draft["schemaVersion"], "recipe_cook_operation.v2")
                self.assertNotIn("createMealLog", draft)
                self.assertEqual(draft["mealType"], "dinner")
                self.assertEqual(draft["shortages"], [])
                self.assertEqual(draft["previewItems"][0]["ingredient_id"], "ingredient-tomato")
                self.assertEqual(draft["previewItems"][0]["requested_quantity"], 1)

        def test_recipe_cook_tools_reject_mismatched_plan_item(self) -> None:
            from app.ai.tools.catalog.recipe import recipe_create_cook_draft, recipe_preview_cook

            with self.SessionLocal() as db:
                recipe = Recipe(
                    id="recipe-preview-mismatch-target",
                    family_id=self.family.id,
                    title="番茄快炒",
                    servings=2,
                    prep_minutes=12,
                    difficulty=Difficulty.EASY,
                    tips="",
                    scene_tags=["家常菜"],
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                other_recipe = Recipe(
                    id="recipe-preview-mismatch-other",
                    family_id=self.family.id,
                    title="盒装牛奶早餐",
                    servings=1,
                    prep_minutes=2,
                    difficulty=Difficulty.EASY,
                    tips="",
                    scene_tags=["早餐"],
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add_all([recipe, other_recipe])
                db.flush()
                db.add(
                    RecipeIngredient(
                        id="recipe-preview-mismatch-ingredient",
                        recipe_id=recipe.id,
                        ingredient_id="ingredient-tomato",
                        ingredient_name="番茄",
                        quantity=2,
                        unit="个",
                        note="切块",
                        sort_order=0,
                    )
                )
                food = Food(
                    id="food-preview-mismatch-other",
                    family_id=self.family.id,
                    name="盒装牛奶",
                    type=FoodType.SELF_MADE,
                    category="早餐",
                    flavor_tags=[],
                    scene_tags=["早餐"],
                    suitable_meal_types=["breakfast"],
                    source_name="自家菜谱",
                    purchase_source="",
                    scene="早餐",
                    notes="",
                    routine_note="",
                    recipe_id=other_recipe.id,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(food)
                db.flush()
                plan_item = FoodPlanItem(
                    id="plan-preview-mismatch-other",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    food_id=food.id,
                    plan_date=date.today(),
                    meal_type=MealType.BREAKFAST,
                    note="早餐计划",
                    status="planned",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(plan_item)
                db.flush()

                context = ToolContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    run_id=None,
                    generation_contracts=frozenset({"recipe_cook_operation.v2"}),
                )
                preview = recipe_preview_cook(context, {"recipeId": recipe.id, "servings": 2, "planItemId": plan_item.id})
                self.assertIsNone(preview["planItem"])
                self.assertEqual(preview["planItemWarning"]["code"], "plan_item_recipe_mismatch")
                self.assertEqual(preview["planItemWarning"]["planItemId"], plan_item.id)
                self.assertEqual(preview["recipe"]["id"], recipe.id)
                with self.assertRaisesRegex(ValueError, "做菜草稿引用的计划项不存在或不匹配当前菜谱"):
                    recipe_create_cook_draft(
                        context,
                        {
                            "draft": {
                                "draftType": "recipe_cook",
                                "schemaVersion": "recipe_cook_operation.v2",
                                "recipeId": recipe.id,
                                "title": recipe.title,
                                "servings": 2,
                                "date": date.today().isoformat(),
                                "mealType": "dinner",
                                "planItemId": plan_item.id,
                                "notes": "",
                                "resultNote": "",
                                "adjustments": "",
                                "rating": None,
                                "previewItems": [],
                                "shortages": [],
                            }
                        },
                    )

        def test_meal_plan_set_status_operation_updates_existing_item(self) -> None:
            with self.SessionLocal() as db:
                food = db.scalar(select(Food).where(Food.id == "food-tomato"))
                assert food is not None
                item = FoodPlanItem(
                    id="plan-status-target",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    food_id=food.id,
                    plan_date=date.today(),
                    meal_type=MealType.DINNER,
                    note="待完成",
                    status="planned",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(item)
                db.flush()
                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="跳过今晚的计划",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-plan-status",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "meal_plan",
                        "payload": {
                            "draftType": "meal_plan",
                            "schemaVersion": "meal_plan_operation.v1",
                            "operations": [
                                {
                                    "action": "set_status",
                                    "targetId": item.id,
                                    "expectedRowVersion": int(item.row_version),
                                    "payload": {"status": "skipped", "reason": "今晚外出"},
                                }
                            ],
                        },
                    },
                )
                self.assertEqual(approval.approval_type, "meal_plan.apply")
                self.assertEqual(approval.request_payload["title"], "确认修改餐食计划")
                self.assertEqual(approval.request_payload["approveLabel"], "修改计划")
                self.assertTrue(draft.payload["operations"][0]["operationId"].startswith("ai_op_item-"))
                service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values=approval.initial_values,
                )
                db.refresh(item)
                self.assertEqual(item.status, "skipped")
                self.assertIsNone(item.completed_at)

        def test_shopping_set_done_operation_updates_existing_item(self) -> None:
            with self.SessionLocal() as db:
                item = ShoppingListItem(
                    id="shopping-done-target",
                    family_id=self.family.id,
                    title="鸡蛋",
                    quantity=Decimal("2"),
                    unit="盒",
                    reason="早餐",
                    done=False,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(item)
                db.flush()
                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="鸡蛋买到了",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-shopping-done",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "shopping_list",
                        "payload": {
                            "draftType": "shopping_list",
                            "schemaVersion": "shopping_list_operation.v1",
                            "operations": [
                                {
                                    "action": "set_done",
                                    "targetId": item.id,
                                    "expectedRowVersion": int(item.row_version),
                                    "payload": {"done": True, "reason": "已采购"},
                                }
                            ],
                        },
                    },
                )
                self.assertEqual(approval.approval_type, "shopping_list.apply")
                self.assertEqual(approval.request_payload["title"], "确认修改购物清单")
                self.assertEqual(approval.request_payload["approveLabel"], "修改清单")
                self.assertTrue(draft.payload["operations"][0]["operationId"].startswith("ai_op_item-"))
                service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values=approval.initial_values,
                )
                db.refresh(item)
                self.assertTrue(item.done)

        def test_ai_approval_business_writes_record_audit_fields_and_activity_logs(self) -> None:
            with self.SessionLocal() as db:
                food = db.scalar(select(Food).where(Food.id == "food-tomato"))
                assert food is not None

                def approve_case(*, suffix: str, draft_type: str, payload: dict) -> dict:
                    activity_count = db.query(ActivityLog).count()
                    approval_audit_count = db.query(AIUserApproval).count()
                    operation_count = db.query(AIOperation).count()
                    service, draft, approval = self._create_ai_approval_for_test(
                        db,
                        draft_type=draft_type,
                        payload=payload,
                        suffix=suffix,
                    )
                    result = self._approve_ai_approval_for_test(service, draft=draft, approval=approval)
                    self.assertEqual(result["operation"]["status"], "completed")
                    self.assertEqual(db.query(AIOperation).count(), operation_count + 1)
                    self.assertEqual(db.query(AIUserApproval).count(), approval_audit_count + 1)
                    self.assertGreater(db.query(ActivityLog).count(), activity_count)
                    approval_audit = db.scalar(
                        select(AIUserApproval).where(
                            AIUserApproval.approval_request_id == approval.id,
                            AIUserApproval.draft_id == draft.id,
                        )
                    )
                    self.assertIsNotNone(approval_audit)
                    assert approval_audit is not None
                    self.assertEqual(approval_audit.approved_by, self.user.id)
                    self.assertEqual(approval_audit.decision, "approved")
                    self.assertEqual(approval_audit.operation_summary["operationId"], result["operation"]["id"])
                    return result

                with self.subTest("ingredient_profile.create"):
                    result = approve_case(
                        suffix="ingredient-create",
                        draft_type="ingredient_profile",
                        payload={
                            "draftType": "ingredient_profile",
                            "schemaVersion": "ingredient_profile_operation.v1",
                            "operations": [
                                {
                                    "operationId": "op-audit-cucumber",
                                    "action": "create",
                                    "payload": {
                                        "name": "审计黄瓜",
                                        "category": "蔬菜",
                                        "default_unit": "根",
                                        "unit_conversions": [],
                                        "default_storage": "冷藏",
                                        "default_expiry_mode": "none",
                                        "notes": "AI 审计创建",
                                        "media_ids": [],
                                    },
                                }
                            ],
                        },
                    )
                    ingredient = db.get(Ingredient, result["business_entity"]["id"])
                    assert ingredient is not None
                    self.assertEqual(ingredient.created_by, self.user.id)
                    self.assertEqual(ingredient.updated_by, self.user.id)
                    self.assertIsNotNone(
                        db.scalar(select(ActivityLog).where(ActivityLog.entity_type == "Ingredient", ActivityLog.entity_id == ingredient.id))
                    )
                    index_job = db.scalar(
                        select(SearchIndexJob).where(
                            SearchIndexJob.family_id == self.family.id,
                            SearchIndexJob.entity_type == "ingredient",
                            SearchIndexJob.entity_id == ingredient.id,
                        )
                    )
                    self.assertIsNotNone(index_job)
                    assert index_job is not None
                    self.assertEqual(index_job.status, "queued")

                with self.subTest("food_profile.create"):
                    result = approve_case(
                        suffix="food-create",
                        draft_type="food_profile",
                        payload={
                            "draftType": "food_profile",
                            "schemaVersion": "food_profile_operation.v1",
                            "action": "create",
                            "payload": {
                                "name": "审计酸奶",
                                "type": "readyMade",
                                "category": "乳品",
                                "flavor_tags": ["酸甜"],
                                "scene_tags": ["早餐"],
                                "suitable_meal_types": ["breakfast"],
                                "source_name": "AI 整理",
                                "purchase_source": "超市",
                                "scene": "早餐",
                                "notes": "AI 审计创建",
                                "routine_note": "",
                                "favorite": False,
                                "recipe_id": None,
                                "media_ids": [],
                            },
                        },
                    )
                    created_food = db.get(Food, result["business_entity"]["id"])
                    assert created_food is not None
                    self.assertEqual(created_food.created_by, self.user.id)
                    self.assertEqual(created_food.updated_by, self.user.id)
                    self.assertIsNotNone(
                        db.scalar(select(ActivityLog).where(ActivityLog.entity_type == "Food", ActivityLog.entity_id == created_food.id))
                    )
                    index_job = db.scalar(
                        select(SearchIndexJob).where(
                            SearchIndexJob.family_id == self.family.id,
                            SearchIndexJob.entity_type == "food",
                            SearchIndexJob.entity_id == created_food.id,
                        )
                    )
                    self.assertIsNotNone(index_job)
                    assert index_job is not None
                    self.assertEqual(index_job.status, "queued")

                with self.subTest("recipe.create"):
                    result = approve_case(
                        suffix="recipe-create",
                        draft_type="recipe",
                        payload={
                            "draftType": "recipe",
                            "schemaVersion": "recipe_operation.v1",
                            "action": "create",
                            "payload": {
                                "title": "审计番茄汤",
                                "servings": 2,
                                "prep_minutes": 18,
                                "difficulty": "easy",
                                "ingredient_items": [
                                    {"ingredient_id": "ingredient-tomato", "ingredient_name": "番茄", "quantity": 1, "unit": "个", "note": "切块"},
                                ],
                                "steps": [
                                    {"title": "备菜", "text": "番茄切块。", "icon": "bowl", "summary": "备菜", "estimated_minutes": 5, "tip": "", "key_points": []},
                                    {"title": "煮汤", "text": "加水煮开。", "icon": "pan", "summary": "煮汤", "estimated_minutes": 8, "tip": "", "key_points": []},
                                ],
                                "tips": "少盐",
                                "scene_tags": ["家常菜"],
                                "media_ids": [],
                            },
                        },
                    )
                    recipe = db.get(Recipe, result["business_entity"]["id"])
                    assert recipe is not None
                    self.assertEqual(recipe.created_by, self.user.id)
                    self.assertEqual(recipe.updated_by, self.user.id)
                    self.assertIsNotNone(
                        db.scalar(select(ActivityLog).where(ActivityLog.entity_type == "Recipe", ActivityLog.entity_id == recipe.id))
                    )

                with self.subTest("meal_plan.create"):
                    result = approve_case(
                        suffix="meal-plan-create",
                        draft_type="meal_plan",
                        payload={
                            "draftType": "meal_plan",
                            "schemaVersion": "meal_plan_operation.v1",
                            "operations": [
                                {
                                    "action": "create",
                                    "payload": {
                                        "date": date.today().isoformat(),
                                        "mealType": "dinner",
                                        "title": food.name,
                                        "foodId": food.id,
                                        "reason": "AI 审计安排",
                                    },
                                }
                            ],
                        },
                    )
                    plan_id = result["business_entity"]["operations"][0]["item"]["id"]
                    plan = db.get(FoodPlanItem, plan_id)
                    assert plan is not None
                    self.assertEqual(plan.created_by, self.user.id)
                    self.assertEqual(plan.updated_by, self.user.id)
                    self.assertIsNotNone(
                        db.scalar(select(ActivityLog).where(ActivityLog.entity_type == "FoodPlanItem", ActivityLog.entity_id == plan.id))
                    )

                with self.subTest("shopping.create"):
                    salt = Ingredient(
                        id="ingredient-shopping-approval-salt",
                        family_id=self.family.id,
                        name="盐",
                        category="调料",
                        default_unit="g",
                        unit_conversions=[],
                        quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                        default_storage="常温",
                        default_expiry_mode=IngredientExpiryMode.NONE,
                        notes="",
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    )
                    db.add(salt)
                    db.flush()
                    result = approve_case(
                        suffix="shopping-create",
                        draft_type="shopping_list",
                        payload={
                            "draftType": "shopping_list",
                            "schemaVersion": "shopping_list_operation.v1",
                            "operations": [
                                {
                                    "action": "create",
                                    "payload": {
                                        "ingredientId": salt.id,
                                        "title": "盐",
                                        "quantityMode": "not_track_quantity",
                                        "displayLabel": "需要补充",
                                        "reason": "调料补充",
                                    },
                                }
                            ],
                        },
                    )
                    shopping_id = result["business_entity"]["operations"][0]["item"]["id"]
                    shopping = db.get(ShoppingListItem, shopping_id)
                    assert shopping is not None
                    self.assertEqual(shopping.ingredient_id, salt.id)
                    self.assertEqual(shopping.quantity_mode, IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY)
                    self.assertEqual(shopping.display_label, "需要补充")
                    self.assertEqual(shopping.created_by, self.user.id)
                    self.assertEqual(shopping.updated_by, self.user.id)
                    self.assertIsNotNone(
                        db.scalar(select(ActivityLog).where(ActivityLog.entity_type == "ShoppingListItem", ActivityLog.entity_id == shopping.id))
                    )

                with self.subTest("shopping.create_food_target"):
                    yogurt = Food(
                        id="food-shopping-approval-yogurt",
                        family_id=self.family.id,
                        name="希腊酸奶",
                        type=FoodType.READY_MADE.value,
                        category="乳品",
                        default_unit="盒",
                        default_storage="冷藏",
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    )
                    db.add(yogurt)
                    db.flush()
                    result = approve_case(
                        suffix="shopping-create-food",
                        draft_type="shopping_list",
                        payload={
                            "draftType": "shopping_list",
                            "schemaVersion": "shopping_list_operation.v1",
                            "operations": [
                                {
                                    "action": "create",
                                    "payload": {
                                        "foodId": yogurt.id,
                                        "title": "酸奶",
                                        "quantity": 3,
                                        "reason": "补充成品库存",
                                    },
                                }
                            ],
                        },
                    )
                    shopping_id = result["business_entity"]["operations"][0]["item"]["id"]
                    shopping = db.get(ShoppingListItem, shopping_id)
                    assert shopping is not None
                    self.assertIsNone(shopping.ingredient_id)
                    self.assertEqual(shopping.food_id, yogurt.id)
                    self.assertEqual(shopping.title, "希腊酸奶")
                    self.assertEqual(shopping.quantity_mode, IngredientQuantityTrackingMode.TRACK_QUANTITY)
                    self.assertEqual(shopping.unit, "盒")

                with self.subTest("meal_log.create"):
                    result = approve_case(
                        suffix="meal-log-create",
                        draft_type="meal_log",
                        payload={
                            "draftType": "meal_log",
                            "schemaVersion": "meal_log_operation.v1",
                            "action": "create",
                            "payload": {
                                "date": date.today().isoformat(),
                                "mealType": "dinner",
                                "foods": [{"foodId": food.id, "name": food.name, "servings": 1, "note": "AI 审计记录"}],
                                "participantUserIds": [self.user.id],
                                "notes": "AI 审计创建",
                                "mood": "",
                                "mediaIds": [],
                            },
                        },
                    )
                    meal_log = db.get(MealLog, result["business_entity"]["id"])
                    assert meal_log is not None
                    self.assertEqual(meal_log.created_by, self.user.id)
                    self.assertEqual(meal_log.updated_by, self.user.id)
                    self.assertIsNotNone(
                        db.scalar(select(ActivityLog).where(ActivityLog.entity_type == "MealLog", ActivityLog.entity_id == meal_log.id))
                    )

                with self.subTest("inventory_operation.dispose"):
                    result = approve_case(
                        suffix="inventory-dispose",
                        draft_type="inventory_operation",
                        payload={
                            "draftType": "inventory_operation",
                            "schemaVersion": "inventory_operation.v1",
                            "operations": [
                                {
                                    "action": "dispose",
                                    "ingredientId": "ingredient-tomato",
                                    "inventoryItemId": "inventory-tomato",
                                    "quantity": 1,
                                    "unit": "个",
                                    "reason": "AI 审计销毁",
                                }
                            ],
                        },
                    )
                    inventory_id = result["business_entity"]["operations"][0]["inventory_item_id"]
                    inventory = db.get(InventoryItem, inventory_id)
                    assert inventory is not None
                    self.assertEqual(inventory.updated_by, self.user.id)
                    self.assertIsNotNone(
                        db.scalar(select(ActivityLog).where(ActivityLog.entity_type == "InventoryItem", ActivityLog.entity_id == inventory.id))
                    )

                with self.subTest("recipe_cook"):
                    recipe = Recipe(
                        id="recipe-audit-cook",
                        family_id=self.family.id,
                        title="审计番茄快炒",
                        servings=1,
                        prep_minutes=10,
                        difficulty=Difficulty.EASY,
                        tips="",
                        scene_tags=["家常菜"],
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    )
                    db.add(recipe)
                    db.flush()
                    db.add(
                        RecipeIngredient(
                            id="recipe-audit-cook-ingredient",
                            recipe_id=recipe.id,
                            ingredient_id="ingredient-tomato",
                            ingredient_name="番茄",
                            quantity=1,
                            unit="个",
                            note="切块",
                            sort_order=0,
                        )
                    )
                    result = approve_case(
                        suffix="recipe-cook",
                        draft_type="recipe_cook",
                        payload={
                            "draftType": "recipe_cook",
                            "schemaVersion": "recipe_cook_operation.v2",
                            "recipeId": recipe.id,
                            "servings": 1,
                            "date": date.today().isoformat(),
                            "mealType": "dinner",
                            "participantUserIds": [self.user.id],
                            "notes": "AI 审计做菜",
                            "resultNote": "完成",
                            "adjustments": "",
                        },
                    )
                    cook_log = db.get(RecipeCookLog, result["business_entity"]["cook_log_id"])
                    assert cook_log is not None
                    self.assertEqual(cook_log.created_by, self.user.id)
                    self.assertEqual(cook_log.updated_by, self.user.id)
                    self.assertIsNotNone(
                        db.scalar(select(ActivityLog).where(ActivityLog.entity_type == "Recipe", ActivityLog.entity_id == recipe.id))
                    )

        def test_ai_create_operations_enqueue_reference_image_generation_with_existing_media(self) -> None:
            from app.ai.images.jobs import _bind_generated_asset_to_target

            with self.SessionLocal() as db:
                configure_family_image_generation(
                    db,
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                )

                def add_upload_media(media_id: str, name: str) -> MediaAsset:
                    asset = MediaAsset(
                        id=media_id,
                        family_id=self.family.id,
                        name=name,
                        url=f"/media/family-ai/{media_id}.png",
                        file_path=f"family-ai/{media_id}.png",
                        source=MediaSource.UPLOAD,
                        alt=name,
                        created_by=self.user.id,
                    )
                    db.add(asset)
                    return asset

                def approve_case(*, draft_type: str, suffix: str, payload: dict) -> dict:
                    service, draft, approval = self._create_ai_approval_for_test(
                        db,
                        draft_type=draft_type,
                        suffix=suffix,
                        payload=payload,
                    )
                    return self._approve_ai_approval_for_test(service, draft=draft, approval=approval)

                ingredient_reference = add_upload_media("media-ai-ingredient-reference", "黄瓜参考图")
                food_reference = add_upload_media("media-ai-food-reference", "酸奶参考图")
                recipe_reference = add_upload_media("media-ai-recipe-reference", "番茄汤参考图")
                db.flush()

                ingredient_result = approve_case(
                    draft_type="ingredient_profile",
                    suffix="ingredient-reference-image",
                    payload={
                        "draftType": "ingredient_profile",
                        "schemaVersion": "ingredient_profile_operation.v1",
                        "operations": [
                            {
                                "operationId": "op-ref-cucumber",
                                "action": "create",
                                "payload": {
                                    "name": "参考黄瓜",
                                    "category": "蔬菜",
                                    "default_unit": "根",
                                    "unit_conversions": [],
                                    "default_storage": "冷藏",
                                    "default_expiry_mode": "none",
                                    "notes": "带参考图创建",
                                    "media_ids": [ingredient_reference.id],
                                },
                            }
                        ],
                    },
                )
                food_result = approve_case(
                    draft_type="food_profile",
                    suffix="food-reference-image",
                    payload={
                        "draftType": "food_profile",
                        "schemaVersion": "food_profile_operation.v1",
                        "action": "create",
                        "payload": {
                            "name": "参考酸奶",
                            "type": "readyMade",
                            "category": "乳品",
                            "flavor_tags": ["酸甜"],
                            "scene_tags": ["早餐"],
                            "suitable_meal_types": ["breakfast"],
                            "source_name": "AI 整理",
                            "purchase_source": "超市",
                            "scene": "早餐",
                            "notes": "带参考图创建",
                            "routine_note": "",
                            "favorite": False,
                            "recipe_id": None,
                            "media_ids": [food_reference.id],
                        },
                    },
                )
                recipe_result = approve_case(
                    draft_type="recipe",
                    suffix="recipe-reference-image",
                    payload={
                        "draftType": "recipe",
                        "schemaVersion": "recipe_operation.v1",
                        "action": "create",
                        "payload": {
                            "title": "参考番茄汤",
                            "servings": 2,
                            "prep_minutes": 18,
                            "difficulty": "easy",
                            "ingredient_items": [
                                {"ingredient_id": "ingredient-tomato", "ingredient_name": "番茄", "quantity": 1, "unit": "个", "note": "切块"},
                            ],
                            "steps": [
                                {"title": "备菜", "text": "番茄切块。", "icon": "bowl", "summary": "备菜", "estimated_minutes": 5, "tip": "", "key_points": []},
                                {"title": "煮汤", "text": "加水煮开。", "icon": "pan", "summary": "煮汤", "estimated_minutes": 8, "tip": "", "key_points": []},
                            ],
                            "tips": "少盐",
                            "scene_tags": ["家常菜"],
                            "media_ids": [recipe_reference.id],
                        },
                    },
                )

                cases = [
                    ("ingredient", ingredient_result["business_entity"]["id"], ingredient_reference.id),
                    ("food", food_result["business_entity"]["id"], food_reference.id),
                    ("recipe", recipe_result["business_entity"]["id"], recipe_reference.id),
                ]
                for entity_type, entity_id, reference_id in cases:
                    with self.subTest(entity_type=entity_type):
                        image_job = db.scalar(
                            select(AIImageGenerationJob).where(
                                AIImageGenerationJob.family_id == self.family.id,
                                AIImageGenerationJob.target_entity_type == entity_type,
                                AIImageGenerationJob.target_entity_id == entity_id,
                            )
                        )
                        self.assertIsNotNone(image_job)
                        assert image_job is not None
                        self.assertEqual(image_job.status, "queued")
                        self.assertEqual(image_job.bind_status, "pending")
                        self.assertEqual(image_job.reference_media_id, reference_id)
                        self.assertEqual(image_job.request_payload["mode"], "reference")
                        self.assertEqual(image_job.request_payload["bind_strategy"], "append")

                recipe_id = recipe_result["business_entity"]["id"]
                recipe_job = db.scalar(
                    select(AIImageGenerationJob).where(
                        AIImageGenerationJob.family_id == self.family.id,
                        AIImageGenerationJob.target_entity_type == "recipe",
                        AIImageGenerationJob.target_entity_id == recipe_id,
                    )
                )
                assert recipe_job is not None
                generated = MediaAsset(
                    id="media-ai-generated-recipe-reference",
                    family_id=self.family.id,
                    name="参考番茄汤 AI 图",
                    url="/media/family-ai/generated-recipe-reference.png",
                    file_path="family-ai/generated-recipe-reference.png",
                    source=MediaSource.AI,
                    generation_mode=ImageGenerationMode.REFERENCE,
                    reference_media_id=recipe_reference.id,
                    alt="参考番茄汤 AI 图",
                    created_by=self.user.id,
                )
                db.add(generated)
                db.flush()
                recipe_job.generated_media_id = generated.id
                self.assertEqual(_bind_generated_asset_to_target(db, recipe_job), "bound")
                db.flush()

                recipe_asset_ids = {
                    asset.id
                    for asset in db.scalars(
                        select(MediaAsset).where(
                            MediaAsset.family_id == self.family.id,
                            MediaAsset.entity_type == "recipe",
                            MediaAsset.entity_id == recipe_id,
                        )
                    )
                }
                self.assertIn(recipe_reference.id, recipe_asset_ids)
                self.assertIn(generated.id, recipe_asset_ids)
                from app.repos.media import get_food_media_map

                synced_food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == recipe_id))
                assert synced_food is not None
                direct_food_assets = list(
                    db.scalars(
                        select(MediaAsset).where(
                            MediaAsset.family_id == self.family.id,
                            MediaAsset.entity_type == "food",
                            MediaAsset.entity_id == synced_food.id,
                        )
                    )
                )
                self.assertEqual(direct_food_assets, [])
                synced_food_assets = get_food_media_map(
                    db,
                    family_id=self.family.id,
                    food_ids=[synced_food.id],
                    foods=[synced_food],
                ).get(("food", synced_food.id), [])
                self.assertTrue(any(asset.source == MediaSource.UPLOAD for asset in synced_food_assets))
                self.assertTrue(any(asset.source == MediaSource.AI and asset.reference_media_id == recipe_reference.id for asset in synced_food_assets))

        def test_target_bound_operation_approvals_create_retry_on_stale_expected_row_version(self) -> None:
            stale_expected_row_version = 999
            with self.SessionLocal() as db:
                food = db.scalar(select(Food).where(Food.id == "food-tomato"))
                ingredient = db.scalar(select(Ingredient).where(Ingredient.id == "ingredient-tomato"))
                assert food is not None
                assert ingredient is not None

                recipe = Recipe(
                    id="recipe-stale-target",
                    family_id=self.family.id,
                    title="冲突菜谱",
                    servings=2,
                    prep_minutes=15,
                    difficulty=Difficulty.EASY,
                    tips="",
                    scene_tags=["家常菜"],
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                plan = FoodPlanItem(
                    id="plan-stale-target",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    food_id=food.id,
                    plan_date=date.today(),
                    meal_type=MealType.DINNER,
                    status="planned",
                    note="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                shopping = ShoppingListItem(
                    id="shopping-stale-target",
                    family_id=self.family.id,
                    title="冲突鸡蛋",
                    quantity=Decimal("2"),
                    unit="盒",
                    reason="早餐",
                    done=False,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                meal_log = MealLog(
                    id="meal-log-stale-target",
                    family_id=self.family.id,
                    date=date.today(),
                    meal_type=MealType.DINNER,
                    participant_user_ids=[self.user.id],
                    notes="原记录",
                    mood="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add_all([recipe, plan, shopping, meal_log])
                db.flush()
                db.add(
                    RecipeIngredient(
                        id="recipe-stale-ingredient",
                        recipe_id=recipe.id,
                        ingredient_id=ingredient.id,
                        ingredient_name=ingredient.name,
                        quantity=1,
                        unit=ingredient.default_unit,
                        note="切块",
                        sort_order=0,
                    )
                )
                db.add(
                    MealLogFood(
                        id="meal-log-food-stale-target",
                        meal_log_id=meal_log.id,
                        food_id=food.id,
                        servings=Decimal("1"),
                        note="",
                    )
                )
                db.flush()

                cases = [
                    (
                        "ingredient-update",
                        "ingredient_profile",
                        {
                            "draftType": "ingredient_profile",
                            "schemaVersion": "ingredient_profile_operation.v1",
                            "operations": [
                                {
                                    "operationId": "op-stale-ing",
                                    "action": "update",
                                    "targetId": ingredient.id,
                                    "expectedRowVersion": stale_expected_row_version,
                                    "payload": {
                                        "name": ingredient.name,
                                        "category": ingredient.category,
                                        "default_unit": ingredient.default_unit,
                                        "unit_conversions": [],
                                        "default_storage": ingredient.default_storage,
                                        "default_expiry_mode": "none",
                                        "notes": "冲突测试",
                                        "media_ids": [],
                                    },
                                }
                            ],
                        },
                    ),
                    (
                        "food-update",
                        "food_profile",
                        {
                            "draftType": "food_profile",
                            "schemaVersion": "food_profile_operation.v1",
                            "action": "update",
                            "targetId": food.id,
                            "expectedRowVersion": stale_expected_row_version,
                            "payload": {
                                "name": food.name,
                                "type": "selfMade",
                                "category": food.category,
                                "flavor_tags": [],
                                "scene_tags": ["家常菜"],
                                "suitable_meal_types": ["dinner"],
                                "source_name": "",
                                "purchase_source": "",
                                "scene": "晚餐",
                                "notes": "冲突测试",
                                "routine_note": "",
                                "favorite": False,
                                "recipe_id": None,
                                "media_ids": [],
                            },
                        },
                    ),
                    (
                        "recipe-update",
                        "recipe",
                        {
                            "draftType": "recipe",
                            "schemaVersion": "recipe_operation.v1",
                            "action": "update",
                            "targetId": recipe.id,
                            "expectedRowVersion": stale_expected_row_version,
                            "payload": {
                                "title": recipe.title,
                                "servings": 2,
                                "prep_minutes": 16,
                                "difficulty": "easy",
                                "ingredient_items": [
                                    {"ingredient_id": ingredient.id, "ingredient_name": ingredient.name, "quantity": 1, "unit": ingredient.default_unit, "note": "切块"},
                                ],
                                "steps": [
                                    {"title": "备菜", "text": "处理番茄。", "icon": "bowl", "summary": "备菜", "estimated_minutes": 5, "tip": "", "key_points": []},
                                    {"title": "烹饪", "text": "加热烹饪。", "icon": "pan", "summary": "烹饪", "estimated_minutes": 8, "tip": "", "key_points": []},
                                ],
                                "tips": "",
                                "scene_tags": ["家常菜"],
                                "media_ids": [],
                            },
                        },
                    ),
                    (
                        "meal-plan-status",
                        "meal_plan",
                        {
                            "draftType": "meal_plan",
                            "schemaVersion": "meal_plan_operation.v1",
                            "operations": [
                                {
                                    "action": "set_status",
                                    "targetId": plan.id,
                                    "expectedRowVersion": stale_expected_row_version,
                                    "payload": {"status": "skipped", "reason": "冲突测试"},
                                }
                            ],
                        },
                    ),
                    (
                        "shopping-done",
                        "shopping_list",
                        {
                            "draftType": "shopping_list",
                            "schemaVersion": "shopping_list_operation.v1",
                            "operations": [
                                {
                                    "action": "set_done",
                                    "targetId": shopping.id,
                                    "expectedRowVersion": stale_expected_row_version,
                                    "payload": {"done": True, "reason": "冲突测试"},
                                }
                            ],
                        },
                    ),
                    (
                        "meal-log-update",
                        "meal_log",
                        {
                            "draftType": "meal_log",
                            "schemaVersion": "meal_log_operation.v1",
                            "action": "update_details",
                            "targetId": meal_log.id,
                            "expectedRowVersion": stale_expected_row_version,
                            "payload": {"notes": "冲突测试", "participantUserIds": [self.user.id], "mood": "", "mediaIds": []},
                        },
                    ),
                    (
                        "recipe-cook",
                        "recipe_cook",
                        {
                            "draftType": "recipe_cook",
                            "schemaVersion": "recipe_cook_operation.v2",
                            "recipeId": recipe.id,
                            "expectedRowVersion": stale_expected_row_version,
                            "servings": 1,
                            "date": date.today().isoformat(),
                            "mealType": "dinner",
                        },
                    ),
                ]

                for suffix, draft_type, payload in cases:
                    with self.subTest(suffix):
                        service, draft, approval = self._create_ai_approval_for_test(
                            db,
                            draft_type=draft_type,
                            payload=payload,
                            suffix=f"stale-{suffix}",
                        )
                        result = self._approve_ai_approval_for_test(service, draft=draft, approval=approval)
                        self.assertEqual(result["operation"]["status"], "failed")
                        self.assertEqual(result["draft"]["status"], "execution_failed")
                        self.assertEqual(result["approval"]["id"], approval.id)
                        self.assertEqual(result["approval"]["status"], "approved")
                        self.assertFalse(result["approval"]["approval_type"].endswith(".retry"))
                        self.assertEqual(
                            result["operation"]["error_message"],
                            "目标状态已变化，请刷新后重新生成草稿",
                        )
                        self.assertEqual(
                            result["operation"]["error_code"],
                            "draft_commit_domain_conflict",
                        )
                        self.assertIs(result["result_part"]["card"]["data"]["canRetryOriginal"], False)
                        self.assertEqual(
                            result["result_part"]["card"]["data"]["errorCode"],
                            "draft_commit_domain_conflict",
                        )

        def test_meal_plan_conflict_result_card_includes_failed_operation_summary(self) -> None:
            with self.SessionLocal() as db:
                food = db.scalar(select(Food).where(Food.id == "food-tomato"))
                assert food is not None
                item = FoodPlanItem(
                    id="plan-retry-target",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    food_id=food.id,
                    plan_date=date.today(),
                    meal_type=MealType.DINNER,
                    note="原计划",
                    status="planned",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(item)
                db.flush()
                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="把这条计划标记完成",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-plan-retry",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "meal_plan",
                        "payload": {
                            "draftType": "meal_plan",
                            "schemaVersion": "meal_plan_operation.v1",
                            "operations": [
                                {
                                    "action": "set_status",
                                    "targetId": item.id,
                                    "expectedRowVersion": 999,
                                    "payload": {"status": "skipped", "reason": "今晚外出"},
                                }
                            ],
                        },
                    },
                )

                decision_data = service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values=approval.initial_values,
                )

                self.assertEqual(decision_data["draft"]["status"], "execution_failed")
                self.assertEqual(decision_data["approval"]["id"], approval.id)
                self.assertEqual(decision_data["approval"]["status"], "approved")
                self.assertEqual(decision_data["approval"]["approval_type"], "meal_plan.apply")
                card_data = decision_data["result_part"]["card"]["data"]
                self.assertIs(card_data["canRetryOriginal"], False)
                failure_summary = card_data["failureSummary"]
                assert isinstance(failure_summary, dict)
                self.assertEqual(len(failure_summary["failedOperationIds"]), 1)
                self.assertEqual(
                    failure_summary["failedOperationIds"][0],
                    decision_data["draft"]["payload"]["operations"][0]["operationId"],
                )
                self.assertIn("状态变更", failure_summary["failedOperationSummaries"][0]["summary"])
                self.assertEqual(
                    failure_summary["failedOperationSummaries"][0]["currentValue"]["label"],
                    "番茄小炒",
                )
                self.assertIn(
                    "planned",
                    failure_summary["failedOperationSummaries"][0]["currentValue"]["summary"],
                )
                self.assertIn(
                    "建议先核对下面的最新内容",
                    failure_summary["failedOperationSummaries"][0]["recoveryHint"],
                )

        def test_workspace_runner_records_approval_outcome_metrics(self) -> None:
            with self.SessionLocal() as db:
                run = AIAgentRun(
                    id="agent-run-approval-metrics",
                    family_id=self.family.id,
                    conversation_id=None,
                    message_id=None,
                    agent_key="meal_plan_agent",
                    feature_key="ai_workspace_chat",
                    intent="meal_plan",
                    input_summary="调整计划",
                    context_summary={},
                    output_summary="",
                    status="waiting_approval",
                    model="fake-model",
                    input={},
                    output={},
                    tool_calls=[],
                    duration_ms=0,
                    created_by=self.user.id,
                )
                db.add(run)
                db.flush()

                run.context_summary = record_approval_outcome_summary(
                    dict(run.context_summary or {}),
                    approval_status="approved",
                    draft_type="meal_plan",
                )
                run.context_summary = record_approval_outcome_summary(
                    dict(run.context_summary or {}),
                    approval_status="rejected",
                    draft_type="meal_plan",
                )
                db.flush()

                metrics = run.context_summary["runMetrics"]
                approval_stats = run.context_summary["approvalStats"]
                self.assertEqual(metrics["approvalApprovedCount"], 1)
                self.assertEqual(metrics["approvalRejectedCount"], 1)
                self.assertEqual(approval_stats["byDraftType"]["meal_plan"]["approved"], 1)
                self.assertEqual(approval_stats["byDraftType"]["meal_plan"]["rejected"], 1)
                self.assertEqual(approval_stats["lastDecision"]["status"], "rejected")
                self.assertEqual(approval_stats["lastDecision"]["draftType"], "meal_plan")

        def test_meal_plan_mixed_operations_use_dynamic_batch_copy(self) -> None:
            with self.SessionLocal() as db:
                food = db.scalar(select(Food).where(Food.id == "food-tomato"))
                assert food is not None
                item = FoodPlanItem(
                    id="plan-mixed-target",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    food_id=food.id,
                    plan_date=date.today(),
                    meal_type=MealType.DINNER,
                    note="旧计划",
                    status="planned",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(item)
                db.flush()
                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="批量调整计划",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-plan-mixed",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                _draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "meal_plan",
                        "payload": {
                            "draftType": "meal_plan",
                            "schemaVersion": "meal_plan_operation.v1",
                            "operations": [
                                {
                                    "action": "create",
                                    "payload": {
                                        "date": date.today().isoformat(),
                                        "mealType": "dinner",
                                        "foodId": food.id,
                                        "title": "番茄炒蛋",
                                    },
                                },
                                {
                                    "action": "delete",
                                    "targetId": item.id,
                                    "expectedRowVersion": int(item.row_version),
                                },
                            ],
                        },
                    },
                )
                self.assertEqual(approval.request_payload["title"], "确认应用 2 项计划调整")
                self.assertEqual(approval.request_payload["approveLabel"], "应用计划变更")

        def test_meal_log_update_details_operation_updates_existing_log(self) -> None:
            friend, _ = self.create_family_member(user_id="user-friend")
            with self.SessionLocal() as db:
                food = db.scalar(select(Food).where(Food.id == "food-tomato"))
                assert food is not None
                meal_log = MealLog(
                    id="meal-log-update-target",
                    family_id=self.family.id,
                    date=date.today(),
                    meal_type=MealType.DINNER,
                    participant_user_ids=[self.user.id],
                    notes="原始备注",
                    mood="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(meal_log)
                db.flush()
                db.add(
                    MealLogFood(
                        id="meal-log-update-entry",
                        meal_log_id=meal_log.id,
                        food_id=food.id,
                        servings=Decimal("1"),
                        note="原始",
                    )
                )
                db.flush()
                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="补充昨晚那顿记录",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-meal-log-update",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "meal_log",
                        "payload": {
                            "draftType": "meal_log",
                            "schemaVersion": "meal_log_operation.v1",
                            "action": "update_details",
                            "targetId": meal_log.id,
                            "expectedRowVersion": int(meal_log.row_version),
                            "payload": {
                                "participantUserIds": [self.user.id, friend.id],
                                "notes": "补充后的备注",
                                "mood": "满足",
                                "mediaIds": [],
                            },
                        },
                    },
                )
                self.assertEqual(approval.approval_type, "meal_log.update")
                service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values=approval.initial_values,
                )
                db.refresh(meal_log)
                self.assertEqual(meal_log.notes, "补充后的备注")
                self.assertEqual(meal_log.mood, "满足")
                self.assertEqual(sorted(meal_log.participant_user_ids), sorted([self.user.id, friend.id]))

        def test_meal_log_rate_food_operation_updates_entry_rating(self) -> None:
            with self.SessionLocal() as db:
                food = db.scalar(select(Food).where(Food.id == "food-tomato"))
                assert food is not None
                meal_log = MealLog(
                    id="meal-log-rate-target",
                    family_id=self.family.id,
                    date=date.today(),
                    meal_type=MealType.DINNER,
                    participant_user_ids=[self.user.id],
                    notes="",
                    mood="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(meal_log)
                db.flush()
                entry = MealLogFood(
                    id="meal-log-rate-entry",
                    meal_log_id=meal_log.id,
                    food_id=food.id,
                    servings=Decimal("1"),
                    note="",
                    rating=None,
                )
                db.add(entry)
                db.flush()
                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="给这顿饭打分",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-meal-log-rate",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "meal_log",
                        "payload": {
                            "draftType": "meal_log",
                            "schemaVersion": "meal_log_operation.v1",
                            "action": "rate_food",
                            "targetId": meal_log.id,
                            "expectedRowVersion": int(meal_log.row_version),
                            "payload": {
                                "foodEntryRatings": [{"id": entry.id, "rating": 4.5}],
                            },
                        },
                    },
                )
                self.assertEqual(approval.approval_type, "meal_log.rate_food")
                service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values=approval.initial_values,
                )
                db.refresh(entry)
                self.assertEqual(entry.rating, Decimal("4.5"))

        def test_meal_log_update_details_bumps_row_version_once(self) -> None:
            with self.SessionLocal() as db:
                food = db.scalar(select(Food).where(Food.id == "food-tomato"))
                assert food is not None
                meal_log = MealLog(
                    id="meal-log-update-bump",
                    family_id=self.family.id,
                    date=date.today(),
                    meal_type=MealType.DINNER,
                    participant_user_ids=[self.user.id],
                    notes="原始备注",
                    mood="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(meal_log)
                db.flush()
                db.add(
                    MealLogFood(
                        id="meal-log-update-bump-entry",
                        meal_log_id=meal_log.id,
                        food_id=food.id,
                        servings=Decimal("1"),
                        note="原始",
                    )
                )
                db.flush()
                base_version = int(meal_log.row_version)
                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="补充昨晚那顿记录",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-meal-log-update-bump",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "meal_log",
                        "payload": {
                            "draftType": "meal_log",
                            "schemaVersion": "meal_log_operation.v1",
                            "action": "update_details",
                            "targetId": meal_log.id,
                            "expectedRowVersion": int(meal_log.row_version),
                            "payload": {
                                "participantUserIds": [self.user.id],
                                "notes": "补充后的备注",
                                "mood": "满足",
                                "mediaIds": [],
                            },
                        },
                    },
                )
                service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values=approval.initial_values,
                )
                db.refresh(meal_log)
                self.assertEqual(meal_log.notes, "补充后的备注")
                self.assertEqual(int(meal_log.row_version), base_version + 1)

        def test_meal_log_composition_draft_normalizes_real_entries_and_inventory_policy(self) -> None:
            from app.services.ai_contracts.draft_validation import normalize_meal_log_draft

            with self.SessionLocal() as db:
                tomato = db.scalar(select(Food).where(Food.id == "food-tomato"))
                assert tomato is not None
                bread = Food(
                    id="food-bread-composition-draft",
                    family_id=self.family.id,
                    name="全麦面包",
                    type=FoodType.PACKAGED,
                    category="主食",
                    flavor_tags=[],
                    scene_tags=[],
                    suitable_meal_types=["breakfast"],
                    source_name="",
                    purchase_source="",
                    scene="",
                    notes="",
                    routine_note="",
                    default_unit="片",
                    favorite=False,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                meal_log = MealLog(
                    id="meal-log-composition-draft",
                    family_id=self.family.id,
                    date=date.today(),
                    meal_type=MealType.DINNER,
                    participant_user_ids=[self.user.id],
                    notes="",
                    mood="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add_all([bread, meal_log])
                db.flush()
                entry = MealLogFood(
                    id="meal-log-composition-draft-entry",
                    meal_log_id=meal_log.id,
                    food_id=tomato.id,
                    servings=Decimal("1"),
                    note="原始",
                    rating=Decimal("4.5"),
                )
                db.add(entry)
                db.flush()

                normalized = normalize_meal_log_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "meal_log",
                        "schemaVersion": "meal_log_operation.v1",
                        "action": "update_composition",
                        "targetId": meal_log.id,
                        "expectedRowVersion": int(meal_log.row_version),
                        "payload": {
                            "foods": [
                                {
                                    "entryId": entry.id,
                                    "foodId": tomato.id,
                                    "servings": 0.5,
                                    "note": "半份",
                                },
                                {
                                    "foodId": bread.id,
                                    "servings": 1,
                                    "note": "新增",
                                },
                            ]
                        },
                    },
                )

                self.assertEqual(normalized["action"], "update_composition")
                self.assertEqual(normalized["expectedRowVersion"], meal_log.row_version)
                self.assertEqual(normalized["payload"]["inventoryAdjustment"], "none")
                self.assertEqual(
                    [item["name"] for item in normalized["payload"]["foods"]],
                    [tomato.name, bread.name],
                )
                self.assertEqual(normalized["payload"]["foods"][0]["entryId"], entry.id)

        def test_meal_log_composition_approval_preserves_frozen_boundary_after_concurrent_change(self) -> None:
            from app.services.ai_contracts.draft_validation import normalize_meal_log_draft
            from app.services.ai_operations.drafts import normalize_ai_draft_payload
            from app.services.ai_operations.meal_logs import execute_meal_log_draft
            from app.services.meal_log_versions import MealLogConflictError, bump_meal_log_collection

            with self.SessionLocal() as db:
                tomato = db.scalar(select(Food).where(Food.id == "food-tomato"))
                assert tomato is not None
                bread = Food(
                    id="food-bread-composition-stale",
                    family_id=self.family.id,
                    name="并发新增面包",
                    type=FoodType.PACKAGED,
                    category="主食",
                    flavor_tags=[],
                    scene_tags=[],
                    suitable_meal_types=["breakfast"],
                    source_name="",
                    purchase_source="",
                    scene="",
                    notes="",
                    routine_note="",
                    default_unit="片",
                    favorite=False,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                meal_log = MealLog(
                    id="meal-log-composition-stale",
                    family_id=self.family.id,
                    date=date.today(),
                    meal_type=MealType.DINNER,
                    participant_user_ids=[self.user.id],
                    notes="",
                    mood="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add_all([bread, meal_log])
                db.flush()
                original_entry = MealLogFood(
                    id="meal-log-composition-stale-original",
                    meal_log_id=meal_log.id,
                    food_id=tomato.id,
                    servings=Decimal("1"),
                    note="原始",
                    rating=None,
                )
                db.add(original_entry)
                db.flush()

                proposal = normalize_meal_log_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "action": "update_composition",
                        "targetId": meal_log.id,
                        "expectedRowVersion": int(meal_log.row_version),
                        "payload": {
                            "foods": [
                                {
                                    "entryId": original_entry.id,
                                    "foodId": tomato.id,
                                    "servings": 0.5,
                                    "note": "半份",
                                }
                            ]
                        },
                    },
                )
                frozen_version = proposal["expectedRowVersion"]
                frozen_before = json.loads(json.dumps(proposal["before"]))

                concurrent_entry = MealLogFood(
                    id="meal-log-composition-stale-concurrent",
                    meal_log_id=meal_log.id,
                    food_id=bread.id,
                    servings=Decimal("1"),
                    note="并发新增",
                    rating=None,
                )
                db.add(concurrent_entry)
                bump_meal_log_collection(meal_log, user_id=self.user.id)
                db.flush()
                self.assertNotEqual(meal_log.row_version, frozen_version)

                approval_payload = normalize_ai_draft_payload(
                    db,
                    draft_type="meal_log",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conversation-meal-composition-stale",
                    payload=proposal,
                    phase="approval",
                )

                self.assertEqual(approval_payload["expectedRowVersion"], frozen_version)
                self.assertEqual(approval_payload["before"], frozen_before)
                with self.assertRaises(MealLogConflictError):
                    execute_meal_log_draft(
                        db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        payload=approval_payload,
                    )

        def test_meal_log_composition_executor_updates_entries_without_changing_food_stock(self) -> None:
            from app.services.ai_contracts.draft_validation import normalize_meal_log_draft
            from app.services.ai_operations.meal_logs import execute_meal_log_draft

            with self.SessionLocal() as db:
                tomato = db.scalar(select(Food).where(Food.id == "food-tomato"))
                assert tomato is not None
                bread = Food(
                    id="food-bread-composition-execute",
                    family_id=self.family.id,
                    name="全麦面包执行",
                    type=FoodType.PACKAGED,
                    category="主食",
                    flavor_tags=[],
                    scene_tags=[],
                    suitable_meal_types=["breakfast"],
                    source_name="",
                    purchase_source="",
                    scene="",
                    notes="",
                    routine_note="",
                    default_unit="片",
                    favorite=False,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                meal_log = MealLog(
                    id="meal-log-composition-execute",
                    family_id=self.family.id,
                    date=date.today(),
                    meal_type=MealType.DINNER,
                    participant_user_ids=[self.user.id],
                    notes="",
                    mood="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add_all([bread, meal_log])
                db.flush()
                bread_batch = InventoryItem(
                    id="inv-bread-composition-execute",
                    family_id=self.family.id,
                    target_type="food",
                    ingredient_id=None,
                    food_id=bread.id,
                    quantity=Decimal("4"),
                    consumed_quantity=Decimal("0"),
                    disposed_quantity=Decimal("0"),
                    unit="片",
                    entered_quantity=Decimal("4"),
                    entered_unit="片",
                    status=InventoryStatus.FRESH,
                    purchase_date=date.today(),
                    storage_location="常温",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(bread_batch)
                db.flush()
                entry = MealLogFood(
                    id="meal-log-composition-execute-entry",
                    meal_log_id=meal_log.id,
                    food_id=tomato.id,
                    servings=Decimal("1"),
                    note="原始",
                    rating=Decimal("4.5"),
                )
                db.add(entry)
                db.flush()
                normalized = normalize_meal_log_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "action": "update_composition",
                        "targetId": meal_log.id,
                        "expectedRowVersion": int(meal_log.row_version),
                        "payload": {
                            "foods": [
                                {
                                    "entryId": entry.id,
                                    "foodId": tomato.id,
                                    "servings": 0.5,
                                    "note": "半份",
                                },
                                {
                                    "foodId": bread.id,
                                    "servings": 1,
                                    "note": "新增",
                                },
                            ]
                        },
                    },
                )

                result, entity_ids = execute_meal_log_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload=normalized,
                )

                db.refresh(bread)
                db.refresh(entry)
                self.assertEqual(entity_ids, [meal_log.id])
                self.assertEqual(len(result["food_entries"]), 2)
                self.assertEqual(entry.servings, Decimal("0.5"))
                self.assertEqual(entry.rating, Decimal("4.5"))
                from app.services.food_inventory import load_food_stock_summary

                self.assertEqual(
                    load_food_stock_summary(db, family_id=self.family.id, food=bread, today=date.today()).total_quantity,
                    Decimal("4"),
                )

        def test_meal_log_rate_food_bumps_row_version_once(self) -> None:
            with self.SessionLocal() as db:
                food = db.scalar(select(Food).where(Food.id == "food-tomato"))
                assert food is not None
                meal_log = MealLog(
                    id="meal-log-rate-bump",
                    family_id=self.family.id,
                    date=date.today(),
                    meal_type=MealType.DINNER,
                    participant_user_ids=[self.user.id],
                    notes="",
                    mood="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(meal_log)
                db.flush()
                entry = MealLogFood(
                    id="meal-log-rate-bump-entry",
                    meal_log_id=meal_log.id,
                    food_id=food.id,
                    servings=Decimal("1"),
                    note="",
                    rating=None,
                )
                db.add(entry)
                db.flush()
                base_version = int(meal_log.row_version)
                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="给这顿饭打分",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-meal-log-rate-bump",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "meal_log",
                        "payload": {
                            "draftType": "meal_log",
                            "schemaVersion": "meal_log_operation.v1",
                            "action": "rate_food",
                            "targetId": meal_log.id,
                            "expectedRowVersion": int(meal_log.row_version),
                            "payload": {
                                "foodEntryRatings": [{"id": entry.id, "rating": 4.5}],
                            },
                        },
                    },
                )
                service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values=approval.initial_values,
                )
                db.refresh(meal_log)
                db.refresh(entry)
                self.assertEqual(entry.rating, Decimal("4.5"))
                self.assertEqual(int(meal_log.row_version), base_version + 1)

        def test_meal_log_update_details_locks_foods_before_meal_log(self) -> None:
            from app.services import meal_log_versions as versions
            from app.services.ai_operations import meal_logs as meal_log_ops

            lock_calls: list[str] = []
            original_inventory_lock = versions.lock_inventory_targets
            original_scalar = Session.scalar

            def tracking_inventory_lock(*args, **kwargs):
                lock_calls.append("food")
                return original_inventory_lock(*args, **kwargs)

            def tracking_scalar(self, statement, *args, **kwargs):
                compiled = str(statement)
                if "FOR UPDATE" in compiled.upper() and "meal_logs" in compiled.lower():
                    lock_calls.append("meal_log")
                return original_scalar(self, statement, *args, **kwargs)

            with self.SessionLocal() as db:
                food = db.scalar(select(Food).where(Food.id == "food-tomato"))
                assert food is not None
                meal_log = MealLog(
                    id="meal-log-update-lock-order",
                    family_id=self.family.id,
                    date=date.today(),
                    meal_type=MealType.DINNER,
                    participant_user_ids=[self.user.id],
                    notes="原始备注",
                    mood="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(meal_log)
                db.flush()
                db.add(
                    MealLogFood(
                        id="meal-log-update-lock-entry",
                        meal_log_id=meal_log.id,
                        food_id=food.id,
                        servings=Decimal("1"),
                        note="原始",
                    )
                )
                db.flush()
                with patch.object(versions, "lock_inventory_targets", side_effect=tracking_inventory_lock):
                    with patch.object(Session, "scalar", tracking_scalar):
                        meal_log_ops.execute_meal_log_draft(
                            db,
                            family_id=self.family.id,
                            user_id=self.user.id,
                            payload={
                                "action": "update_details",
                                "targetId": meal_log.id,
                                "expectedRowVersion": int(meal_log.row_version),
                                "payload": {
                                    "participantUserIds": [self.user.id],
                                    "notes": "锁序验证",
                                    "mood": "",
                                    "mediaIds": [],
                                },
                            },
                        )
            self.assertEqual(lock_calls, ["food", "meal_log"])

        def test_meal_log_create_does_not_create_record_operation(self) -> None:
            with self.SessionLocal() as db:
                food = db.scalar(select(Food).where(Food.id == "food-tomato"))
                assert food is not None
                from app.services.ai_operations.meal_logs import execute_meal_log_draft
                from app.models.domain import MealLogRecordOperation

                result, entity_ids = execute_meal_log_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "action": "create",
                        "payload": {
                            "date": date.today().isoformat(),
                            "mealType": MealType.DINNER.value,
                            "foods": [{"foodId": food.id, "name": food.name, "servings": 1}],
                            "participantUserIds": [self.user.id],
                            "notes": "AI create",
                            "mood": "",
                            "mediaIds": [],
                        },
                    },
                )
                db.commit()
                self.assertEqual(len(entity_ids), 1)
                self.assertEqual(result["notes"], "AI create")
                self.assertEqual(
                    db.scalar(select(func.count()).select_from(MealLogRecordOperation)),
                    0,
                )

        def test_food_profile_update_operation_updates_existing_food(self) -> None:
            with self.SessionLocal() as db:
                food = Food(
                    id="food-yogurt",
                    family_id=self.family.id,
                    name="蓝莓酸奶",
                    type=FoodType.READY_MADE,
                    category="饮品",
                    flavor_tags=["酸"],
                    scene_tags=["早餐"],
                    suitable_meal_types=["breakfast"],
                    source_name="原品牌",
                    purchase_source="超市",
                    scene="早餐",
                    notes="旧备注",
                    routine_note="",
                    default_storage="冷藏",
                    favorite=False,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(food)
                db.flush()

                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="更新蓝莓酸奶资料",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-food-update",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "food_profile",
                        "payload": {
                            "draftType": "food_profile",
                            "schemaVersion": "food_profile_operation.v1",
                            "action": "update",
                            "targetId": food.id,
                            "expectedRowVersion": int(food.row_version),
                            "payload": {
                                "name": "蓝莓酸奶升级版",
                                "type": "readyMade",
                                "category": "乳品",
                                "flavor_tags": ["酸甜"],
                                "scene_tags": ["早餐"],
                                "suitable_meal_types": ["breakfast"],
                                "source_name": "新品牌",
                                "purchase_source": "会员店",
                                "scene": "早餐",
                                "notes": "新备注",
                                "routine_note": "冷藏后更好喝",
                                "price": 16,
                                "rating": 5,
                                "repurchase": True,
                                "default_unit": "瓶",
                                "favorite": True,
                                "recipe_id": None,
                                "media_ids": [],
                            },
                        },
                    },
                )
                self.assertEqual(approval.approval_type, "food.update")
                result = service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values=approval.initial_values,
                )
                self.assertEqual(result["operation"]["business_entity_type"], "Food")
                db.refresh(food)
                self.assertEqual(food.name, "蓝莓酸奶升级版")
                self.assertEqual(food.category, "乳品")
                self.assertTrue(food.favorite)
                self.assertEqual(food.source_name, "新品牌")
                self.assertEqual(food.default_storage, "冷藏")

        def test_food_profile_set_favorite_operation_updates_existing_food(self) -> None:
            with self.SessionLocal() as db:
                food = Food(
                    id="food-favorite-toggle",
                    family_id=self.family.id,
                    name="盒装牛奶",
                    type=FoodType.READY_MADE,
                    category="乳品",
                    flavor_tags=[],
                    scene_tags=["早餐"],
                    suitable_meal_types=["breakfast"],
                    source_name="常买品牌",
                    purchase_source="超市",
                    scene="早餐",
                    notes="",
                    routine_note="",
                    favorite=False,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(food)
                db.flush()

                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="收藏盒装牛奶",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-food-favorite",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "food_profile",
                        "payload": {
                            "draftType": "food_profile",
                            "schemaVersion": "food_profile_operation.v1",
                            "action": "set_favorite",
                            "targetId": food.id,
                            "expectedRowVersion": int(food.row_version),
                            "payload": {"favorite": True},
                        },
                    },
                )
                self.assertEqual(approval.approval_type, "food.favorite")
                # Rows created before the canonical Draft status migration may
                # still carry the legacy ``pending`` value.  The approval path
                # must accept that row and persist the canonical outcome.
                draft.status = "pending"
                db.flush()
                decision_result = service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values=approval.initial_values,
                )
                self.assertEqual(decision_result["draft"]["status"], "executed")
                db.refresh(food)
                self.assertTrue(food.favorite)
                index_job = db.scalar(
                    select(SearchIndexJob).where(
                        SearchIndexJob.family_id == self.family.id,
                        SearchIndexJob.entity_type == "food",
                        SearchIndexJob.entity_id == food.id,
                    )
                )
                self.assertIsNotNone(index_job)
                assert index_job is not None
                self.assertEqual(index_job.status, "queued")

        def test_ingredient_profile_update_operation_updates_existing_ingredient(self) -> None:
            with self.SessionLocal() as db:
                ingredient = Ingredient(
                    id="ingredient-yogurt-starter",
                    family_id=self.family.id,
                    name="原味酸奶",
                    category="乳品",
                    default_unit="盒",
                    unit_conversions=[],
                    default_storage="冷藏",
                    default_expiry_mode=IngredientExpiryMode.DAYS,
                    default_expiry_days=7,
                    default_low_stock_threshold=1,
                    notes="旧备注",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(ingredient)
                db.flush()

                service = AIApplicationService(db, provider=FakeChatProvider())
                conversation = service._get_or_create_conversation(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    prompt="更新原味酸奶食材档案",
                    quick_task=None,
                )
                message = AIMessage(
                    id="ai-message-ingredient-update",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    parts=[],
                    created_by=self.user.id,
                )
                db.add(message)
                db.flush()
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload={
                        "draft_type": "ingredient_profile",
                        "payload": {
                            "draftType": "ingredient_profile",
                            "schemaVersion": "ingredient_profile_operation.v1",
                            "operations": [
                                {
                                    "operationId": "op-yogurt-update",
                                    "action": "update",
                                    "targetId": ingredient.id,
                                    "expectedRowVersion": int(ingredient.row_version),
                                    "payload": {
                                        "name": "希腊酸奶",
                                        "category": "乳品",
                                        "default_unit": "盒",
                                        "unit_conversions": [{"unit": "杯", "ratio_to_default": 1}],
                                        "default_storage": "冷藏",
                                        "default_expiry_mode": "days",
                                        "default_expiry_days": 10,
                                        "default_low_stock_threshold": 2,
                                        "notes": "新版备注",
                                        "media_ids": [],
                                    },
                                }
                            ],
                        },
                    },
                )
                self.assertEqual(approval.approval_type, "ingredient.update")
                result = service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values=approval.initial_values,
                )
                self.assertEqual(result["operation"]["business_entity_type"], "Ingredient")
                db.refresh(ingredient)
                self.assertEqual(ingredient.name, "希腊酸奶")
                self.assertEqual(ingredient.default_expiry_days, 10)
                self.assertEqual(ingredient.default_low_stock_threshold, 2)
                self.assertEqual(ingredient.unit_conversions[0]["unit"], "杯")

        def test_ingredient_profile_update_preserves_presence_tracking_mode_when_omitted(self) -> None:
            from app.services.ai_contracts.draft_validation import normalize_ingredient_profile_draft

            with self.SessionLocal() as db:
                ingredient = Ingredient(
                    id="ingredient-presence-profile-update",
                    family_id=self.family.id,
                    name="香菜",
                    category="蔬菜",
                    default_unit="把",
                    unit_conversions=[],
                    quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                    default_storage="冷藏",
                    default_expiry_mode=IngredientExpiryMode.NONE,
                    notes="旧备注",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(ingredient)
                db.flush()

                normalized = normalize_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    payload={
                        "draftType": "ingredient_profile",
                        "schemaVersion": "ingredient_profile_operation.v1",
                        "operations": [
                            {
                                "operationId": "op-cilantro-update",
                                "action": "update",
                                "targetId": ingredient.id,
                                "expectedRowVersion": int(ingredient.row_version),
                                "payload": {
                                    "name": "香菜",
                                    "category": "蔬菜",
                                    "default_unit": "把",
                                    "unit_conversions": [],
                                    "default_storage": "冷藏",
                                    "default_expiry_mode": "none",
                                    "notes": "新版备注",
                                },
                            }
                        ],
                    },
                )

                self.assertEqual(
                    normalized["operations"][0]["payload"]["quantity_tracking_mode"],
                    IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY.value,
                )

        def test_ingredient_tracking_transition_draft_stamps_current_inventory_boundaries(self) -> None:
            from app.services.ai_contracts.draft_validation import normalize_ingredient_profile_draft

            with self.SessionLocal() as db:
                ingredient = Ingredient(
                    id="ingredient-tracking-transition-draft",
                    family_id=self.family.id,
                    name="鸡蛋",
                    category="蛋奶",
                    default_unit="个",
                    unit_conversions=[],
                    quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                    default_storage="冷藏",
                    default_expiry_mode=IngredientExpiryMode.DAYS,
                    default_expiry_days=20,
                    default_low_stock_threshold=2,
                    notes="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                batch = InventoryItem(
                    id="inventory-tracking-transition-draft",
                    family_id=self.family.id,
                    ingredient_id=ingredient.id,
                    quantity=Decimal("12"),
                    consumed_quantity=Decimal("2"),
                    disposed_quantity=Decimal("0"),
                    unit="个",
                    status=InventoryStatus.FRESH,
                    purchase_date=date.today(),
                    expiry_date=None,
                    storage_location="冷藏",
                    low_stock_threshold=Decimal("2"),
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add_all([ingredient, batch])
                db.flush()

                normalized = normalize_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    payload={
                        "draftType": "ingredient_profile",
                        "schemaVersion": "ingredient_profile_operation.v1",
                        "operations": [
                            {
                                "operationId": "op-stamp-boundaries",
                                "action": "transition_tracking_mode",
                                "targetId": ingredient.id,
                                "expectedRowVersion": int(ingredient.row_version),
                                "payload": {
                                    "target_mode": "not_track_quantity",
                                    "presence_resolution": {
                                        "availability_level": "sufficient",
                                        "inventory_status": "fresh",
                                        "purchase_date": date.today().isoformat(),
                                        "expiry_date": None,
                                        "storage_location": "冷藏",
                                        "notes": "",
                                        "mark_inventory_confirmed": False,
                                    },
                                },
                            }
                        ],
                    },
                )

                op0 = normalized["operations"][0]
                self.assertEqual(op0["action"], "transition_tracking_mode")
                self.assertEqual(
                    op0["payload"]["expected_ingredient_row_version"],
                    ingredient.row_version,
                )
                self.assertIsNone(op0["payload"]["expected_state_row_version"])
                self.assertEqual(
                    op0["payload"]["observed_batches"],
                    [
                        {
                            "inventory_item_id": batch.id,
                            "expected_row_version": batch.row_version,
                        }
                    ],
                )

        def test_ingredient_tracking_transition_approval_preserves_frozen_batches_after_concurrent_change(self) -> None:
            from app.services.ai_contracts.draft_validation import normalize_ingredient_profile_draft
            from app.services.ai_operations.drafts import normalize_ai_draft_payload
            from app.services.ai_operations.ingredients import execute_ingredient_profile_draft
            from app.services.inventory_versions import InventoryConflictError

            with self.SessionLocal() as db:
                ingredient = Ingredient(
                    id="ingredient-tracking-transition-stale",
                    family_id=self.family.id,
                    name="并发鸡蛋",
                    category="蛋奶",
                    default_unit="个",
                    unit_conversions=[],
                    quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                    default_storage="冷藏",
                    default_expiry_mode=IngredientExpiryMode.DAYS,
                    default_expiry_days=20,
                    default_low_stock_threshold=2,
                    notes="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                original_batch = InventoryItem(
                    id="inventory-tracking-transition-stale-original",
                    family_id=self.family.id,
                    ingredient_id=ingredient.id,
                    quantity=Decimal("6"),
                    consumed_quantity=Decimal("0"),
                    disposed_quantity=Decimal("0"),
                    unit="个",
                    status=InventoryStatus.FRESH,
                    purchase_date=date.today(),
                    expiry_date=None,
                    storage_location="冷藏",
                    low_stock_threshold=Decimal("2"),
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add_all([ingredient, original_batch])
                db.flush()

                proposal = normalize_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    payload={
                        "draftType": "ingredient_profile",
                        "schemaVersion": "ingredient_profile_operation.v1",
                        "operations": [
                            {
                                "operationId": "op-stale-trans",
                                "action": "transition_tracking_mode",
                                "targetId": ingredient.id,
                                "expectedRowVersion": int(ingredient.row_version),
                                "payload": {
                                    "target_mode": "not_track_quantity",
                                    "presence_resolution": {
                                        "availability_level": "sufficient",
                                        "inventory_status": "fresh",
                                        "purchase_date": date.today().isoformat(),
                                        "expiry_date": None,
                                        "storage_location": "冷藏",
                                        "notes": "",
                                        "mark_inventory_confirmed": False,
                                    },
                                },
                            }
                        ],
                    },
                )
                frozen_batches = json.loads(json.dumps(proposal["operations"][0]["payload"]["observed_batches"]))
                frozen_before = json.loads(json.dumps(proposal["operations"][0]["before"]))

                db.add(
                    InventoryItem(
                        id="inventory-tracking-transition-stale-concurrent",
                        family_id=self.family.id,
                        ingredient_id=ingredient.id,
                        quantity=Decimal("6"),
                        consumed_quantity=Decimal("0"),
                        disposed_quantity=Decimal("0"),
                        unit="个",
                        status=InventoryStatus.FRESH,
                        purchase_date=date.today(),
                        expiry_date=None,
                        storage_location="冷藏",
                        low_stock_threshold=Decimal("2"),
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    )
                )
                db.flush()

                approval_payload = normalize_ai_draft_payload(
                    db,
                    draft_type="ingredient_profile",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conversation-ingredient-transition-stale",
                    payload=proposal,
                    phase="approval",
                )

                self.assertEqual(approval_payload["operations"][0]["payload"]["observed_batches"], frozen_batches)
                self.assertEqual(approval_payload["operations"][0]["before"], frozen_before)
                with self.assertRaises(InventoryConflictError):
                    execute_ingredient_profile_draft(
                        db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        payload=approval_payload,
                    )

        def test_ingredient_tracking_transition_executor_reuses_atomic_transition_service(self) -> None:
            from app.services.ai_contracts.draft_validation import normalize_ingredient_profile_draft
            from app.services.ai_operations.ingredients import execute_ingredient_profile_draft

            with self.SessionLocal() as db:
                ingredient = Ingredient(
                    id="ingredient-tracking-transition-execute",
                    family_id=self.family.id,
                    name="鸡蛋执行",
                    category="蛋奶",
                    default_unit="个",
                    unit_conversions=[],
                    quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                    default_storage="冷藏",
                    default_expiry_mode=IngredientExpiryMode.DAYS,
                    default_expiry_days=20,
                    default_low_stock_threshold=2,
                    notes="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                batch = InventoryItem(
                    id="inventory-tracking-transition-execute",
                    family_id=self.family.id,
                    ingredient_id=ingredient.id,
                    quantity=Decimal("12"),
                    consumed_quantity=Decimal("2"),
                    disposed_quantity=Decimal("0"),
                    unit="个",
                    status=InventoryStatus.FRESH,
                    purchase_date=date.today(),
                    expiry_date=None,
                    storage_location="冷藏",
                    low_stock_threshold=Decimal("2"),
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add_all([ingredient, batch])
                db.flush()
                normalized = normalize_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    payload={
                        "draftType": "ingredient_profile",
                        "schemaVersion": "ingredient_profile_operation.v1",
                        "operations": [
                            {
                                "operationId": "op-exec-trans",
                                "action": "transition_tracking_mode",
                                "targetId": ingredient.id,
                                "expectedRowVersion": int(ingredient.row_version),
                                "payload": {
                                    "target_mode": "not_track_quantity",
                                    "presence_resolution": {
                                        "availability_level": "sufficient",
                                        "inventory_status": "fresh",
                                        "purchase_date": date.today().isoformat(),
                                        "expiry_date": None,
                                        "storage_location": "冷藏",
                                        "notes": "",
                                        "mark_inventory_confirmed": False,
                                    },
                                },
                            }
                        ],
                    },
                )

                result = execute_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload=normalized,
                )

                db.refresh(ingredient)
                db.refresh(batch)
                self.assertEqual(result.id, ingredient.id)
                self.assertEqual(
                    ingredient.quantity_tracking_mode,
                    IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                )
                self.assertIsNone(ingredient.default_low_stock_threshold)
                self.assertEqual(batch.quantity - batch.consumed_quantity, Decimal("10"))

        def test_ingredient_profile_draft_rejects_explicit_tracking_mode_change(self) -> None:
            from app.services.ai_contracts.draft_validation import normalize_ingredient_profile_draft

            with self.SessionLocal() as db:
                ingredient = Ingredient(
                    id="ingredient-presence-profile-transition-draft",
                    family_id=self.family.id,
                    name="葱花",
                    category="蔬菜",
                    default_unit="把",
                    unit_conversions=[],
                    quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                    default_storage="冷藏",
                    default_expiry_mode=IngredientExpiryMode.NONE,
                    notes="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(ingredient)
                db.flush()

                with self.assertRaisesRegex(ValueError, "专用的跟踪模式切换接口"):
                    normalize_ingredient_profile_draft(
                        db,
                        family_id=self.family.id,
                        payload={
                            "draftType": "ingredient_profile",
                            "schemaVersion": "ingredient_profile_operation.v1",
                            "operations": [
                                {
                                    "operationId": "op-reject-mode",
                                    "action": "update",
                                    "targetId": ingredient.id,
                                    "expectedRowVersion": int(ingredient.row_version),
                                    "payload": {
                                        "name": "葱花",
                                        "category": "蔬菜",
                                        "default_unit": "把",
                                        "quantity_tracking_mode": "track_quantity",
                                        "unit_conversions": [],
                                        "default_storage": "冷藏",
                                        "default_expiry_mode": "none",
                                        "notes": "",
                                    },
                                }
                            ],
                        },
                    )

        def test_ingredient_profile_executor_rejects_legacy_tracking_mode_change_draft(self) -> None:
            from app.services.ai_operations.ingredients import execute_ingredient_profile_draft

            with self.SessionLocal() as db:
                ingredient = Ingredient(
                    id="ingredient-presence-profile-transition-executor",
                    family_id=self.family.id,
                    name="蒜末",
                    category="蔬菜",
                    default_unit="份",
                    unit_conversions=[],
                    quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                    default_storage="冷藏",
                    default_expiry_mode=IngredientExpiryMode.NONE,
                    notes="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(ingredient)
                db.flush()

                with self.assertRaisesRegex(ValueError, "专用的跟踪模式切换接口"):
                    execute_ingredient_profile_draft(
                        db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        payload={
                            "draftType": "ingredient_profile",
                            "schemaVersion": "ingredient_profile_operation.v1",
                            "operations": [
                                {
                                    "operationId": "op-exec-reject-mode",
                                    "action": "update",
                                    "targetId": ingredient.id,
                                    "expectedRowVersion": int(ingredient.row_version),
                                    "payload": {
                                        "name": "蒜末",
                                        "category": "蔬菜",
                                        "default_unit": "份",
                                        "quantity_tracking_mode": "track_quantity",
                                        "unit_conversions": [],
                                        "default_storage": "冷藏",
                                        "default_expiry_mode": "none",
                                        "notes": "",
                                        "media_ids": [],
                                    },
                                }
                            ],
                        },
                    )

                self.assertEqual(
                    ingredient.quantity_tracking_mode,
                    IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                )

        def test_workspace_runner_builds_business_entity_artifacts_for_approved_decision(self) -> None:
            with self.SessionLocal() as db:
                service = AIApplicationService(db, provider=FakeChatProvider())
                artifacts = service._approval_decision_artifacts(
                    {
                        "approval": {"id": "approval-1", "status": "approved"},
                        "draft": {"id": "draft-1", "draft_type": "meal_plan"},
                        "operation": {
                            "id": "operation-1",
                            "status": "completed",
                            "business_entity_type": "FoodPlanItem",
                        },
                        "business_entity": {
                            "operations": [
                                {
                                    "operationId": "op-item-1",
                                    "action": "create",
                                    "item": {
                                        "id": "plan-1",
                                        "title": "番茄炒蛋",
                                        "updated_at": "2026-06-15T09:00:00Z",
                                        "date": "2026-06-15",
                                        "meal_type": "dinner",
                                    },
                                }
                            ]
                        },
                    }
                )

            self.assertEqual(artifacts[0]["type"], "approval_decision")
            business_artifact = artifacts[1]
            self.assertEqual(business_artifact["type"], "meal_plan")
            self.assertEqual(business_artifact["kind"], "business_entity")
            self.assertEqual(business_artifact["entityId"], "plan-1")
            self.assertEqual(business_artifact["updatedAt"], "2026-06-15T09:00:00Z")
            self.assertEqual(business_artifact["sourceDraftId"], "draft-1")
            self.assertEqual(business_artifact["sourceOperationId"], "operation-1")
            self.assertEqual(business_artifact["summary"], "番茄炒蛋")

        def test_workspace_runner_keeps_recipe_result_as_single_entity(self) -> None:
            with self.SessionLocal() as db:
                service = AIApplicationService(db, provider=FakeChatProvider())
                decision_result = {
                    "approval": {
                        "id": "approval-recipe",
                        "status": "approved",
                        "approval_type": "recipe.create",
                    },
                    "draft": {
                        "id": "draft-recipe",
                        "draft_type": "recipe",
                        "payload": {"title": "炒蛋和番茄"},
                    },
                    "operation": {
                        "id": "operation-recipe",
                        "status": "completed",
                        "business_entity_type": "Recipe",
                    },
                    "business_entity": {
                        "id": "recipe-1",
                        "title": "炒蛋和番茄",
                        "steps": [
                            {"summary": "处理食材"},
                            {"summary": "炒蛋和番茄"},
                            {"summary": "煮汤和下面"},
                            {"summary": "回锅调味出锅"},
                        ],
                    },
                }
                artifacts = service._approval_decision_artifacts(decision_result)
                business_artifacts = [artifact for artifact in artifacts if artifact.get("kind") == "business_entity"]
                entities = build_operation_result_entities(
                    draft_type="recipe",
                    approval_type="recipe.create",
                    draft_payload=decision_result["draft"]["payload"],
                    business_artifacts=business_artifacts,
                )

            self.assertEqual(len(business_artifacts), 1)
            self.assertEqual(business_artifacts[0]["entityId"], "recipe-1")
            self.assertEqual(business_artifacts[0]["summary"], "炒蛋和番茄")
            self.assertEqual(len(entities), 1)
            self.assertEqual(entities[0]["label"], "炒蛋和番茄")

        def test_workspace_runner_uses_inventory_ingredient_name_for_result_label(self) -> None:
            with self.SessionLocal() as db:
                service = AIApplicationService(db, provider=FakeChatProvider())
                decision_result = {
                    "approval": {
                        "id": "approval-inventory",
                        "status": "approved",
                        "approval_type": "inventory.operation",
                    },
                    "draft": {
                        "id": "draft-inventory",
                        "draft_type": "inventory_operation",
                        "payload": {
                            "draftType": "inventory_operation",
                            "operations": [{"action": "dispose"}],
                        },
                    },
                    "operation": {
                        "id": "operation-inventory",
                        "status": "completed",
                        "business_entity_type": "InventoryItem",
                    },
                    "business_entity": {
                        "operations": [
                            {
                                "operationId": "op-dispose-1",
                                "operation": "dispose",
                                "inventory_item": {
                                    "id": "inventory-egg",
                                    "ingredient_name": "鸡蛋",
                                },
                            }
                        ]
                    },
                }
                artifacts = service._approval_decision_artifacts(decision_result)
                business_artifacts = [artifact for artifact in artifacts if artifact.get("kind") == "business_entity"]
                entities = build_operation_result_entities(
                    draft_type="inventory_operation",
                    approval_type="inventory.operation",
                    draft_payload=decision_result["draft"]["payload"],
                    business_artifacts=business_artifacts,
                )

            self.assertEqual(len(business_artifacts), 1)
            self.assertEqual(business_artifacts[0]["summary"], "鸡蛋")
            self.assertEqual(len(entities), 1)
            self.assertEqual(entities[0]["label"], "鸡蛋")
            self.assertEqual(entities[0]["operationLabel"], "销毁")

        def test_workspace_service_loads_current_value_for_failed_meal_plan_operation(self) -> None:
            with self.SessionLocal() as db:
                food = Food(
                    id="food-current-value",
                    family_id=self.family.id,
                    name="番茄炒蛋",
                    type=FoodType.SELF_MADE,
                    category="家常菜",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                item = FoodPlanItem(
                    id="plan-current-value",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    food_id=food.id,
                    food=food,
                    plan_date=date(2026, 6, 15),
                    meal_type=MealType.DINNER,
                    status="planned",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add_all([food, item])
                db.flush()

                service = AIApplicationService(db, provider=FakeChatProvider())
                current = service._operation_current_value(
                    family_id=self.family.id,
                    draft_type="meal_plan",
                    target_id=item.id,
                )

            assert current is not None
            self.assertEqual(current["id"], item.id)
            self.assertEqual(current["label"], "番茄炒蛋")
            self.assertIn("2026-06-15", current["summary"])
            self.assertEqual(current["payload"]["status"], "planned")

        def test_approved_meal_plan_writes_one_transaction_level_highlight(self) -> None:
            with self.SessionLocal() as db:
                service, draft, approval = self._create_ai_approval_for_test(
                    db,
                    draft_type="meal_plan",
                    payload=_highlight_meal_plan_payload(suffix="success"),
                    suffix="highlight-success",
                )
                result = self._approve_ai_approval_for_test(
                    service,
                    draft=draft,
                    approval=approval,
                )
                self.assertEqual(result["operation"]["status"], "completed")
                db.commit()

            with self.SessionLocal() as db:
                rows = list(
                    db.scalars(
                        select(ActivityLog).where(
                            ActivityLog.family_id == self.family.id,
                            ActivityLog.highlight_kind.is_not(None),
                        )
                    )
                )
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0].entity_type, "AIOperation")
                self.assertEqual(rows[0].highlight_kind, ActivityHighlightKind.MEAL_PLAN)

        def test_approved_shopping_list_is_audit_only_without_highlight(self) -> None:
            with self.SessionLocal() as db:
                salt = Ingredient(
                    id="ingredient-shopping-highlight-salt",
                    family_id=self.family.id,
                    name="高亮测试盐",
                    category="调料",
                    default_unit="g",
                    unit_conversions=[],
                    quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                    default_storage="常温",
                    default_expiry_mode=IngredientExpiryMode.NONE,
                    notes="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(salt)
                db.flush()
                service, draft, approval = self._create_ai_approval_for_test(
                    db,
                    draft_type="shopping_list",
                    payload={
                        "draftType": "shopping_list",
                        "schemaVersion": "shopping_list_operation.v1",
                        "operations": [
                            {
                                "action": "create",
                                "payload": {
                                    "ingredientId": salt.id,
                                    "title": "高亮测试盐",
                                    "quantityMode": "not_track_quantity",
                                    "displayLabel": "需要补充",
                                    "reason": "高亮原子性购物清单对照",
                                },
                            }
                        ],
                    },
                    suffix="highlight-shopping-audit",
                )
                result = self._approve_ai_approval_for_test(
                    service,
                    draft=draft,
                    approval=approval,
                )
                self.assertEqual(result["operation"]["status"], "completed")
                shopping_id = result["business_entity"]["operations"][0]["item"]["id"]
                self.assertIsNotNone(db.get(ShoppingListItem, shopping_id))
                db.commit()

            with self.SessionLocal() as db:
                highlight_count = db.scalar(
                    select(func.count(ActivityLog.id)).where(
                        ActivityLog.family_id == self.family.id,
                        ActivityLog.highlight_kind.is_not(None),
                    )
                )
                self.assertEqual(highlight_count, 0)
                shopping = db.scalar(
                    select(ShoppingListItem).where(
                        ShoppingListItem.family_id == self.family.id,
                        ShoppingListItem.reason == "高亮原子性购物清单对照",
                    )
                )
                self.assertIsNotNone(shopping)

        def test_rejected_meal_plan_writes_no_business_entity_or_highlight(self) -> None:
            reason = "高亮原子性测试 rejected"
            with self.SessionLocal() as db:
                service, draft, approval = self._create_ai_approval_for_test(
                    db,
                    draft_type="meal_plan",
                    payload=_highlight_meal_plan_payload(suffix="rejected"),
                    suffix="highlight-rejected",
                )
                result = service._apply_approval_decision(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=approval.conversation_id,
                    approval_id=approval.id,
                    decision="rejected",
                    draft_version=draft.version,
                    values={},
                )
                self.assertEqual(result["draft"]["status"], "rejected")
                self.assertIsNone(result["operation"])
                db.commit()

            with self.SessionLocal() as db:
                plan = db.scalar(
                    select(FoodPlanItem).where(
                        FoodPlanItem.family_id == self.family.id,
                        FoodPlanItem.note == reason,
                    )
                )
                self.assertIsNone(plan)
                highlight_count = db.scalar(
                    select(func.count(ActivityLog.id)).where(
                        ActivityLog.family_id == self.family.id,
                        ActivityLog.highlight_kind.is_not(None),
                    )
                )
                self.assertEqual(highlight_count, 0)

        def test_after_success_fault_rolls_back_meal_plan_and_highlight(self) -> None:
            with self.SessionLocal() as db:
                service, draft, approval = self._create_ai_approval_for_test(
                    db,
                    draft_type="meal_plan",
                    payload=_highlight_meal_plan_payload(suffix="after-success"),
                    suffix="highlight-after-success-fault",
                )
                with patch(
                    "app.services.ai_operations.approval_decisions.draft_operation_registry.after_success",
                    side_effect=RuntimeError("after_success fault"),
                ):
                    result = self._approve_ai_approval_for_test(
                        service,
                        draft=draft,
                        approval=approval,
                    )
                self.assertEqual(result["operation"]["status"], "failed")
                self.assertEqual(result["draft"]["status"], "pending_retry")
                plan_id = (result.get("business_entity") or {}).get("operations", [{}])[0].get("item", {}).get("id")
                db.commit()

            with self.SessionLocal() as db:
                if plan_id:
                    self.assertIsNone(db.get(FoodPlanItem, plan_id))
                plan = db.scalar(
                    select(FoodPlanItem).where(
                        FoodPlanItem.family_id == self.family.id,
                        FoodPlanItem.note == "高亮原子性测试 after-success",
                    )
                )
                self.assertIsNone(plan)
                highlight_count = db.scalar(
                    select(func.count(ActivityLog.id)).where(
                        ActivityLog.family_id == self.family.id,
                        ActivityLog.highlight_kind.is_not(None),
                    )
                )
                self.assertEqual(highlight_count, 0)

        def test_classifier_fault_rolls_back_meal_plan_and_highlight(self) -> None:
            with self.SessionLocal() as db:
                service, draft, approval = self._create_ai_approval_for_test(
                    db,
                    draft_type="meal_plan",
                    payload=_highlight_meal_plan_payload(suffix="classifier"),
                    suffix="highlight-classifier-fault",
                )
                with patch(
                    "app.services.ai_operations.commit_coordinator.classify_approval_highlight",
                    side_effect=RuntimeError("classifier fault"),
                ):
                    result = self._approve_ai_approval_for_test(
                        service,
                        draft=draft,
                        approval=approval,
                    )
                self.assertEqual(result["operation"]["status"], "failed")
                self.assertEqual(result["draft"]["status"], "pending_retry")
                plan_id = (result.get("business_entity") or {}).get("operations", [{}])[0].get("item", {}).get("id")
                db.commit()

            with self.SessionLocal() as db:
                if plan_id:
                    self.assertIsNone(db.get(FoodPlanItem, plan_id))
                plan = db.scalar(
                    select(FoodPlanItem).where(
                        FoodPlanItem.family_id == self.family.id,
                        FoodPlanItem.note == "高亮原子性测试 classifier",
                    )
                )
                self.assertIsNone(plan)
                highlight_count = db.scalar(
                    select(func.count(ActivityLog.id)).where(
                        ActivityLog.family_id == self.family.id,
                        ActivityLog.highlight_kind.is_not(None),
                    )
                )
                self.assertEqual(highlight_count, 0)

        def test_activity_flush_fault_rolls_back_meal_plan_and_highlight(self) -> None:
            def raise_on_ai_operation_activity(session, flush_context, instances=None):
                for obj in session.new:
                    if isinstance(obj, ActivityLog) and obj.entity_type == "AIOperation":
                        raise RuntimeError("activity flush fault")

            with self.SessionLocal() as db:
                service, draft, approval = self._create_ai_approval_for_test(
                    db,
                    draft_type="meal_plan",
                    payload=_highlight_meal_plan_payload(suffix="activity-flush"),
                    suffix="highlight-activity-flush-fault",
                )
                event.listen(db, "before_flush", raise_on_ai_operation_activity)
                try:
                    result = self._approve_ai_approval_for_test(
                        service,
                        draft=draft,
                        approval=approval,
                    )
                finally:
                    event.remove(db, "before_flush", raise_on_ai_operation_activity)
                self.assertEqual(result["operation"]["status"], "failed")
                self.assertEqual(result["draft"]["status"], "pending_retry")
                plan_id = (result.get("business_entity") or {}).get("operations", [{}])[0].get("item", {}).get("id")
                db.commit()

            with self.SessionLocal() as db:
                if plan_id:
                    self.assertIsNone(db.get(FoodPlanItem, plan_id))
                plan = db.scalar(
                    select(FoodPlanItem).where(
                        FoodPlanItem.family_id == self.family.id,
                        FoodPlanItem.note == "高亮原子性测试 activity-flush",
                    )
                )
                self.assertIsNone(plan)
                highlight_count = db.scalar(
                    select(func.count(ActivityLog.id)).where(
                        ActivityLog.family_id == self.family.id,
                        ActivityLog.highlight_kind.is_not(None),
                    )
                )
                self.assertEqual(highlight_count, 0)
