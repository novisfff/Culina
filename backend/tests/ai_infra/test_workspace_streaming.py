import threading
import time
from queue import Queue
from types import SimpleNamespace
from typing import Any

from app.services.ai_contracts.errors import ApprovalRequired
from app.services.ai_contracts.locks import SHARED_SQLITE_WRITE_LOCK as _SQLITE_CHECKPOINT_LOCK
from app.ai.harness.workspace_runner import WorkspaceHarnessRunner
from app.ai.workflows.runner_support.stream_bridge import consume_stream_graph_worker
from app.models.domain import AIConversationEvent
from app.services.ai_timeline import AITimelineService

from ._support import *


def _tool_names(tools) -> set[str]:
    current_tools = tools()
    return {tool.name for tool in current_tools}


def _emit_text(message_handler, text: str) -> None:
    if message_handler is not None:
        message_handler(text)


def test_stream_worker_reports_runner_initialization_failure_and_done_marker() -> None:
    event_queue: Queue[Any] = Queue()
    done = object()
    error = RuntimeError("runner init failed")

    consume_stream_graph_worker(
        db_bind=None,
        provider_factory=None,
        event_queue=event_queue,
        graph_stream=lambda _runner: iter(()),
        handle_update=lambda _runner, _update: iter(()),
        enqueue=lambda _event, _data: None,
        is_disconnected=lambda: False,
        before_graph=None,
        after_graph=None,
        on_worker_exception=None,
        runner_factory=lambda: (_ for _ in ()).throw(error),
        perf_context=None,
        stream_done_marker=done,
    )

    assert event_queue.get_nowait() is error
    assert event_queue.get_nowait() is done


def test_stream_worker_reports_close_failure_and_done_marker(monkeypatch) -> None:
    event_queue: Queue[Any] = Queue()
    done = object()
    error = RuntimeError("runner close failed")
    runner = SimpleNamespace(_direct_stream_sink=None, db=SimpleNamespace(commit=lambda: None))

    monkeypatch.setattr(
        "app.ai.workflows.runner_support.stream_bridge.make_stream_worker_runner",
        lambda **_kwargs: (runner, lambda: (_ for _ in ()).throw(error)),
    )

    consume_stream_graph_worker(
        db_bind=None,
        provider_factory=None,
        event_queue=event_queue,
        graph_stream=lambda _runner: iter(()),
        handle_update=lambda _runner, _update: iter(()),
        enqueue=lambda _event, _data: None,
        is_disconnected=lambda: False,
        before_graph=None,
        after_graph=None,
        on_worker_exception=None,
        runner_factory=None,
        perf_context=None,
        stream_done_marker=done,
    )

    assert isinstance(event_queue.get_nowait(), RuntimeError)
    assert event_queue.get_nowait() is done


class BlockingStreamingChatProvider(BaseChatProvider):
    model_name = "blocking-stream-model"

    def __init__(self, first_delta_persisted: threading.Event, continue_stream: threading.Event) -> None:
        self.first_delta_persisted = first_delta_persisted
        self.continue_stream = continue_stream

    def generate(self, *, system: str, user: str) -> ChatProviderResult:
        raise AssertionError("streaming chat should not call blocking generate")

    def stream_generate(self, *, system: str, user: str):
        yield "第一段"
        self.first_delta_persisted.set()
        if not self.continue_stream.wait(timeout=5):
            raise RuntimeError("stream test timed out")
        yield "第二段"

    def generate_with_tools(
        self,
        *,
        system: str,
        user: str,
        tools,
        tool_handler,
        message_handler=None,
        max_rounds: int = 8,
    ) -> ChatProviderResult:
        del tools, tool_handler, max_rounds
        chunks = []
        for chunk in self.stream_generate(system=system, user=user):
            chunks.append(chunk)
            _emit_text(message_handler, chunk)
        text = "".join(chunks)
        return ChatProviderResult(
            text=text,
            status="completed",
            model=self.model_name,
        )


class EmptyApprovalFollowupProvider(BaseChatProvider):
    model_name = "empty-approval-followup-model"

    def __init__(self) -> None:
        self.usage_attribution = None
        self.calls = 0

    def generate(self, *, system: str, user: str) -> ChatProviderResult:
        raise AssertionError("approval follow-up should use stream_generate")

    def stream_generate(self, *, system: str, user: str, usage_attribution=None):
        del system, user
        self.calls += 1
        self.usage_attribution = usage_attribution
        if False:
            yield ""

    def generate_with_tools(
        self,
        *,
        system: str,
        user: str,
        tools,
        tool_handler,
        message_handler=None,
        max_rounds: int = 8,
    ) -> ChatProviderResult:
        raise AssertionError("approval follow-up test should not run the orchestrator loop")


class ProviderFailureAfterApprovalProvider(BaseChatProvider):
    """Commit the first approval, then return a normal provider failure."""

    model_name = "provider-failure-after-approval-model"

    def __init__(self) -> None:
        self.calls = 0

    def generate(self, *, system: str, user: str) -> ChatProviderResult:
        raise AssertionError("workspace orchestrator should use generate_with_tools")

    def stream_generate(self, *, system: str, user: str):
        raise AssertionError("this regression uses the orchestrator Provider path")

    def generate_with_tools(
        self,
        *,
        system: str,
        user: str,
        tools,
        tool_handler,
        message_handler=None,
        max_rounds: int = 8,
    ) -> ChatProviderResult:
        del system, user, message_handler, max_rounds
        self.calls += 1
        if self.calls > 1:
            return ChatProviderResult(
                text=None,
                status="failed",
                model=self.model_name,
                error="provider unavailable after approval",
            )
        tool_handler("skill.inject", {"skills": ["food_profile"], "reason": "测试审批后 Provider 失败"})
        assert "food_profile.create_draft" in _tool_names(tools)
        tool_handler(
            "food_profile.create_draft",
            {
                "draft": {
                    "draftType": "food_profile",
                    "schemaVersion": "food_profile_operation.v1",
                    "action": "create",
                    "payload": {
                        "name": "审批后失败测试食物",
                        "type": "readyMade",
                        "category": "测试",
                    },
                }
            },
        )
        raise AssertionError("food_profile.create_draft should interrupt for approval")


class ProviderExceptionAfterApprovalProvider(ProviderFailureAfterApprovalProvider):
    """Raise from the continuation to cover the worker-exception path."""

    model_name = "provider-exception-after-approval-model"

    def generate_with_tools(
        self,
        *,
        system: str,
        user: str,
        tools,
        tool_handler,
        message_handler=None,
        max_rounds: int = 8,
    ) -> ChatProviderResult:
        if self.calls == 0:
            return super().generate_with_tools(
                system=system,
                user=user,
                tools=tools,
                tool_handler=tool_handler,
                message_handler=message_handler,
                max_rounds=max_rounds,
            )
        self.calls += 1
        raise RuntimeError("provider disconnected after approval")


class BlockingApprovalResumeProvider(BaseChatProvider):
    model_name = "blocking-approval-resume-model"

    def __init__(
        self,
        approval_commit_persisted: threading.Event,
        resume_started: threading.Event,
        continue_resume: threading.Event,
    ) -> None:
        self.approval_commit_persisted = approval_commit_persisted
        self.resume_started = resume_started
        self.continue_resume = continue_resume
        self.commit_seen_at_resume_start = False

    def generate(self, *, system: str, user: str) -> ChatProviderResult:
        raise AssertionError("workspace orchestrator should use generate_with_tools")

    def stream_generate(self, *, system: str, user: str):
        raise AssertionError("approval resume should not use stream_generate")

    def generate_with_tools(
        self,
        *,
        system: str,
        user: str,
        tools,
        tool_handler,
        message_handler=None,
        max_rounds: int = 8,
    ) -> ChatProviderResult:
        del system, user, tools, tool_handler, message_handler, max_rounds
        self.commit_seen_at_resume_start = self.approval_commit_persisted.is_set()
        self.resume_started.set()
        if not self.continue_resume.wait(timeout=5):
            raise RuntimeError("approval resume stream test timed out")
        return ChatProviderResult(
            text="已确认菜谱，图片生成任务已开始。",
            status="completed",
            model=self.model_name,
        )


class ProgressiveMultiDraftProvider(BaseChatProvider):
    model_name = "progressive-multi-draft-model"

    def __init__(self) -> None:
        self.active_calls = 0

    def generate(self, *, system: str, user: str) -> ChatProviderResult:
        raise AssertionError("workspace orchestrator should use generate_with_tools")

    def stream_generate(self, *, system: str, user: str):
        del system, user
        raise AssertionError("approval resume should continue through the orchestrator agent loop")

    def generate_with_tools(
        self,
        *,
        system: str,
        user: str,
        tools,
        tool_handler,
        message_handler=None,
        max_rounds: int = 8,
    ) -> ChatProviderResult:
        del system, max_rounds
        payload = decode_provider_user_payload(user)
        tool_handler("skill.inject", {"skills": ["meal_plan", "meal_log"], "reason": "需要先安排餐食，确认后继续记录餐食"})
        tool_names = _tool_names(tools)
        assert "meal_plan.create_draft" in tool_names
        assert "meal_log.create_draft" in tool_names
        current_artifacts = payload.get("currentRunArtifacts") if isinstance(payload.get("currentRunArtifacts"), list) else []
        approval_artifacts = [
            artifact
            for artifact in current_artifacts
            if isinstance(artifact, dict)
            and artifact.get("type") == "approval_decision"
            and artifact.get("status") == "approved"
        ]
        meal_plan_draft = {
            "draftType": "meal_plan",
            "schemaVersion": "meal_plan_operation.v1",
            "operations": [
                {
                    "operationId": "op-stream-plan-1",
                    "action": "create",
                    "payload": {
                        "date": date.today().isoformat(),
                        "mealType": "dinner",
                        "title": "番茄小炒",
                        "foodId": "food-tomato",
                        "recipeId": "",
                        "reason": "先安排晚餐",
                        "usedInventory": [],
                        "missingIngredients": [],
                    },
                }
            ],
        }
        meal_log_draft = {
            "draftType": "meal_log",
            "schemaVersion": "meal_log_operation.v1",
            "action": "create",
            "payload": {
                "date": date.today().isoformat(),
                "mealType": "dinner",
                "foods": [{"foodId": "food-tomato", "name": "番茄小炒", "servings": 1, "note": "搭配晚餐"}],
                "notes": "记录晚餐",
            },
        }
        self.active_calls += 1
        if self.active_calls == 1:
            text = "我先生成餐食计划草稿，确认后再继续记录餐食。"
            _emit_text(message_handler, text)
            tool_handler(
                "meal_plan.create_draft",
                {"draft": meal_plan_draft},
            )
            return ChatProviderResult(
                text=text,
                status="waiting_approval",
                model=self.model_name,
            )
        assert approval_artifacts
        decision_payload = approval_artifacts[-1].get("payload", {})
        assert decision_payload.get("draft", {}).get("draft_type") == "meal_plan"
        text = "已确认餐食计划。接下来我根据已确认的餐食计划生成餐食记录草稿。"
        _emit_text(message_handler, text)
        tool_handler("meal_log.create_draft", {"draft": meal_log_draft})
        return ChatProviderResult(
            text=text,
            status="waiting_approval",
            model=self.model_name,
        )


class BlockingProgressiveRecipeDraftProvider(BaseChatProvider):
    model_name = "blocking-progressive-recipe-draft-model"

    def __init__(self, draft_published: threading.Event, continue_stream: threading.Event) -> None:
        self.draft_published = draft_published
        self.continue_stream = continue_stream

    def generate(self, *, system: str, user: str) -> ChatProviderResult:
        raise AssertionError("workspace orchestrator should use generate_with_tools")

    def generate_with_tools(
        self,
        *,
        system: str,
        user: str,
        tools,
        tool_handler,
        message_handler=None,
        max_rounds: int = 8,
    ) -> ChatProviderResult:
        del system, user, max_rounds
        tool_handler("skill.inject", {"skills": ["recipe_draft"], "reason": "需要生成菜谱草稿"})
        assert "recipe.create_draft" in _tool_names(tools)
        text = "我先生成菜谱草稿。"
        _emit_text(message_handler, text)
        try:
            tool_handler(
                "recipe.create_draft",
                {
                    "draft": {
                        "draftType": "recipe",
                        "schemaVersion": "recipe_operation.v1",
                        "action": "create",
                        "payload": {
                            "title": "番茄鸡蛋面",
                            "servings": 2,
                            "prep_minutes": 20,
                            "difficulty": "easy",
                            "ingredient_items": [
                                {"ingredient_id": "ingredient-tomato", "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": ""},
                            ],
                            "steps": [
                                {
                                    "title": "备菜",
                                    "text": "番茄切块，鸡蛋打散。",
                                    "icon": "bowl",
                                    "summary": "备菜",
                                    "estimated_minutes": 5,
                                    "tip": "",
                                    "key_points": [],
                                },
                                {
                                    "title": "煮面",
                                    "text": "煮面后加入番茄鸡蛋汤底。",
                                    "icon": "pan",
                                    "summary": "煮熟",
                                    "estimated_minutes": 15,
                                    "tip": "",
                                    "key_points": [],
                                },
                                {
                                    "title": "调味",
                                    "text": "出锅前尝味，按家人口味少量加盐。",
                                    "icon": "plate",
                                    "summary": "调味出锅",
                                    "estimated_minutes": 2,
                                    "tip": "",
                                    "key_points": [],
                                },
                            ],
                            "tips": "",
                            "scene_tags": [],
                            "media_ids": [],
                        },
                    }
                },
            )
        except ApprovalRequired:
            self.draft_published.set()
            if not self.continue_stream.wait(timeout=5):
                raise RuntimeError("stream test timed out")
            raise
        return ChatProviderResult(
            text=text,
            status="waiting_approval",
            model=self.model_name,
        )


class PreviewedRecipeDraftProvider(BaseChatProvider):
    model_name = "previewed-recipe-draft-model"

    def generate(self, *, system: str, user: str) -> ChatProviderResult:
        raise AssertionError("workspace orchestrator should use generate_with_tools")

    def generate_with_tools(
        self,
        *,
        system: str,
        user: str,
        tools,
        tool_handler,
        message_handler=None,
        tool_preview_handler=None,
        max_rounds: int = 8,
    ) -> ChatProviderResult:
        del system, user, max_rounds
        tool_handler("skill.inject", {"skills": ["recipe_draft"], "reason": "需要生成菜谱草稿"})
        assert "recipe.create_draft" in _tool_names(tools)
        event_id = tool_preview_handler("recipe.create_draft", "0", "running") if tool_preview_handler is not None else None
        _emit_text(message_handler, "我先生成菜谱草稿。")
        tool_handler(
            "recipe.create_draft",
            {
                "draft": {
                    "draftType": "recipe",
                    "schemaVersion": "recipe_operation.v1",
                    "action": "create",
                    "payload": {
                        "title": "番茄鸡蛋面",
                        "servings": 2,
                        "prep_minutes": 20,
                        "difficulty": "easy",
                        "ingredient_items": [
                            {"ingredient_id": "ingredient-tomato", "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": ""},
                        ],
                        "steps": [
                            {"title": "备菜", "text": "番茄切块，鸡蛋打散。", "icon": "bowl", "summary": "备菜", "estimated_minutes": 5, "tip": "", "key_points": []},
                            {"title": "煮面", "text": "煮面后加入番茄鸡蛋汤底。", "icon": "pan", "summary": "煮熟", "estimated_minutes": 15, "tip": "", "key_points": []},
                            {"title": "调味", "text": "出锅前少量加盐调味。", "icon": "plate", "summary": "调味出锅", "estimated_minutes": 2, "tip": "", "key_points": []},
                        ],
                        "tips": "",
                        "scene_tags": [],
                        "media_ids": [],
                    },
                }
            },
            event_id,
        )
        return ChatProviderResult(text="我先生成菜谱草稿。", status="waiting_approval", model=self.model_name)


class ProviderFollowupAfterDraftProvider(PreviewedRecipeDraftProvider):
    def __init__(self) -> None:
        self.calls = 0
        self.followup_calls = 0

    def generate_with_tools(self, **kwargs) -> ChatProviderResult:
        self.calls += 1
        return super().generate_with_tools(**kwargs)

    def stream_generate(self, *, system: str, user: str, usage_attribution=None):
        del system, user, usage_attribution
        self.followup_calls += 1
        yield "确认后我已继续处理。"


class RetrySameDraftProvider(BaseChatProvider):
    model_name = "retry-same-draft-model"

    def __init__(self) -> None:
        self.calls = 0

    def generate(self, *, system: str, user: str) -> ChatProviderResult:
        raise AssertionError("workspace orchestrator should use generate_with_tools")

    def generate_with_tools(
        self,
        *,
        system: str,
        user: str,
        tools,
        tool_handler,
        message_handler=None,
        max_rounds: int = 8,
    ) -> ChatProviderResult:
        del system, user, max_rounds
        tool_handler("skill.inject", {"skills": ["shopping_list"], "reason": "需要生成购物清单草稿"})
        assert "shopping.create_draft" in _tool_names(tools)
        draft = {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list_operation.v1",
            "operations": [
                {
                    "operationId": "op-retry-shop-1",
                    "action": "create",
                    "payload": {"ingredientId": "ingredient-tomato", "title": "番茄", "quantity": 1, "unit": "个", "reason": "早餐"},
                }
            ],
        }
        text = "我先生成购物清单草稿。"
        _emit_text(message_handler, text)
        self.calls += 1
        tool_handler("shopping.create_draft", {"draft": draft})
        return ChatProviderResult(
            text=text,
            status="waiting_approval",
            model=self.model_name,
        )


class CommitGatedRecipeProvider(BaseChatProvider):
    model_name = "commit-gated-recipe-model"

    def __init__(self) -> None:
        self.active_calls = 0

    def generate(self, *, system: str, user: str) -> ChatProviderResult:
        raise AssertionError("workspace orchestrator should use generate_with_tools")

    def generate_with_tools(
        self,
        *,
        system: str,
        user: str,
        tools,
        tool_handler,
        message_handler=None,
        max_rounds: int = 8,
    ) -> ChatProviderResult:
        del system, user, max_rounds
        tool_handler("skill.inject", {"skills": ["recipe_draft", "meal_plan"], "reason": "先创建菜谱，确认后才能安排餐食计划"})
        self.active_calls += 1
        tool_names = _tool_names(tools)
        assert "recipe.create_draft" in tool_names
        assert "meal_plan.create_draft" in tool_names
        recipe_draft = {
            "draftType": "recipe",
            "schemaVersion": "recipe_operation.v1",
            "action": "create",
            "payload": {
                "title": "红烧牛肉",
                "servings": 2,
                "prep_minutes": 45,
                "difficulty": "medium",
                "ingredient_items": [{"ingredient_id": "ingredient-tomato", "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": ""}],
                "steps": [
                    {
                        "title": "焯水",
                        "text": "牛肉冷水下锅，煮出浮沫后捞出冲净。",
                        "icon": "pan",
                        "summary": "去除浮沫",
                        "estimated_minutes": 10,
                        "tip": "",
                        "key_points": [],
                    },
                    {
                        "title": "炒香",
                        "text": "锅中加少量油，放入牛肉和调味料炒香。",
                        "icon": "pan",
                        "summary": "炒出香味",
                        "estimated_minutes": 8,
                        "tip": "",
                        "key_points": [],
                    },
                    {
                        "title": "炖煮",
                        "text": "加入热水，小火炖煮至牛肉软烂。",
                        "icon": "timer",
                        "summary": "炖到软烂",
                        "estimated_minutes": 45,
                        "tip": "",
                        "key_points": [],
                    }
                ],
                "tips": "",
                "scene_tags": [],
                "media_ids": [],
            },
        }
        text = "我先创建红烧牛肉菜谱草稿，确认后再安排到明天晚餐。"
        _emit_text(message_handler, text)
        tool_handler(
            "recipe.create_draft",
            {"draft": recipe_draft},
        )
        return ChatProviderResult(
            text=text,
            status="waiting_approval",
            model=self.model_name,
        )


class RepeatedReadToolProvider(BaseChatProvider):
    model_name = "repeated-read-tool-model"

    def __init__(self) -> None:
        self.blocked_result: dict | None = None

    def generate(self, *, system: str, user: str) -> ChatProviderResult:
        raise AssertionError("workspace orchestrator should use generate_with_tools")

    def generate_with_tools(
        self,
        *,
        system: str,
        user: str,
        tools,
        tool_handler,
        message_handler=None,
        max_rounds: int = 8,
    ) -> ChatProviderResult:
        del system, user, max_rounds
        tool_handler("skill.inject", {"skills": ["meal_plan"], "reason": "需要读取库存"})
        assert "inventory.read" in _tool_names(tools)
        read_payload = {"view": "available", "limit": 5}
        tool_handler("inventory.read", read_payload)
        tool_handler("inventory.read", read_payload)
        tool_handler("inventory.read", read_payload)
        self.blocked_result = tool_handler("inventory.read", read_payload)
        text = "我已基于已有库存读取结果停止重复查询。"
        _emit_text(message_handler, text)
        return ChatProviderResult(
            text=text,
            status="completed",
            model=self.model_name,
        )


def _sse_events(body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        event_name = ""
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                data_lines.append(line.removeprefix("data:").strip())
        if event_name and data_lines:
            events.append((event_name, json.loads("\n".join(data_lines))))
    return events


def _response_event(body: str) -> dict:
    for event_name, data in reversed(_sse_events(body)):
        if event_name == "response":
            return data
    raise AssertionError("response event missing")


class AIWorkspaceStreamingTestCase(AIAgentInfraTestCase):
        def test_stream_chat_logs_concise_orchestrator_turn_summary(self) -> None:
            class LoggingChatProvider(BaseChatProvider):
                model_name = "logging-provider-model"

                def generate(self, *, system: str, user: str) -> ChatProviderResult:
                    raise AssertionError("workspace orchestrator should use generate_with_tools")

                def generate_with_tools(
                    self,
                    *,
                    system: str,
                    user: str,
                    tools,
                    tool_handler,
                    message_handler=None,
                    max_rounds: int = 8,
                ) -> ChatProviderResult:
                    del system, user, tools, tool_handler, max_rounds
                    if message_handler is not None:
                        message_handler("收到。")
                    return ChatProviderResult(text="收到。", status="completed", model=self.model_name)

            with self.SessionLocal() as db:
                with self.assertLogs("app.ai.workflows.orchestrator.agent", level="INFO") as logs:
                    events = list(
                        AIApplicationService(db, provider=LoggingChatProvider()).stream_chat(
                            family_id=self.family.id,
                            user_id=self.user.id,
                            message="随便聊聊",
                            client_run_id="agent_run-log-summary-test",
                        )
                    )

            self.assertTrue(any(event_name == "message_delta" for event_name, _data in events))
            summary_logs = [message for message in logs.output if "AI orchestrator turn completed" in message]
            self.assertEqual(len(summary_logs), 1)
            self.assertIn("run_id=agent_run-log-summary-test", summary_logs[0])
            self.assertIn("model=logging-provider-model", summary_logs[0])
            self.assertIn("status=completed", summary_logs[0])
            self.assertIn("prefix_messages=", summary_logs[0])
            self.assertIn("runtime_chars=", summary_logs[0])

        def test_stream_chat_yields_delta_before_orchestrator_node_finishes(self) -> None:
            first_delta_persisted = threading.Event()
            continue_stream = threading.Event()
            provider = BlockingStreamingChatProvider(first_delta_persisted, continue_stream)

            with self.SessionLocal() as db:
                stream = AIApplicationService(db, provider=provider).stream_chat(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    message="随便聊聊",
                    client_run_id="agent_run-realtime-delta-test",
                )
                event_name, data = next(stream)
                self.assertEqual(event_name, "message_delta")
                self.assertEqual(data["delta"], "第一段")
                self.assertTrue(first_delta_persisted.is_set())

                continue_stream.set()
                remaining_events = list(stream)

            self.assertTrue(any(event_name == "response" for event_name, _data in remaining_events))

        def test_transient_stream_scrubs_history_in_worker_before_success_response(self) -> None:
            with self.SessionLocal() as db:
                events = list(
                    AIApplicationService(db, provider=FakeChatProvider()).stream_chat(
                        family_id=self.family.id,
                        user_id=self.user.id,
                        message="不要保存这段对话",
                        client_run_id="agent_run-transient-stream-success",
                        discard_history_on_terminal=True,
                    )
                )

            response = next(data for event, data in events if event == "response")
            conversation_id = response["conversation_id"]
            self.assertEqual(response["run"]["id"], "agent_run-transient-stream-success")
            with self.SessionLocal() as db:
                self.assertIsNone(db.get(AIConversation, conversation_id))
                run = db.get(AIAgentRun, "agent_run-transient-stream-success")
                assert run is not None
                self.assertIsNone(run.conversation_id)
                self.assertIsNone(run.message_id)
                self.assertEqual(run.input_summary, "")
                self.assertEqual(run.output_summary, "")
                self.assertEqual(run.input, {})
                self.assertEqual(run.output, {})
                self.assertEqual(run.tool_calls, [])

        def test_transient_stream_scrubs_history_after_worker_failure(self) -> None:
            with self.SessionLocal() as db:
                events = list(
                    AIApplicationService(db, provider=FailingStreamingChatProvider()).stream_chat(
                        family_id=self.family.id,
                        user_id=self.user.id,
                        message="失败也不要保存",
                        client_run_id="agent_run-transient-stream-failure",
                        discard_history_on_terminal=True,
                    )
                )

            response = next(data for event, data in events if event == "response")
            self.assertEqual(response["run"]["status"], "failed")
            with self.SessionLocal() as db:
                run = db.get(AIAgentRun, "agent_run-transient-stream-failure")
                assert run is not None
                self.assertEqual(run.status, "failed")
                self.assertIsNone(run.conversation_id)
                self.assertIsNone(run.message_id)
                self.assertEqual(run.input_summary, "")
                self.assertEqual(run.output_summary, "")
                self.assertEqual(run.input, {})
                self.assertEqual(run.output, {})
                self.assertEqual(run.tool_calls, [])
                self.assertIsNone(run.error)
                self.assertEqual(db.query(AIConversation).count(), 0)

        def test_transient_stream_disconnect_still_scrubs_history_when_worker_finishes(self) -> None:
            first_delta_persisted = threading.Event()
            continue_stream = threading.Event()
            provider = BlockingStreamingChatProvider(first_delta_persisted, continue_stream)

            with self.SessionLocal() as db:
                stream = AIApplicationService(db, provider=provider).stream_chat(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    message="断开连接也不要保存",
                    client_run_id="agent_run-transient-stream-disconnect",
                    discard_history_on_terminal=True,
                )
                event_name, _data = next(stream)
                self.assertEqual(event_name, "message_delta")
                self.assertTrue(first_delta_persisted.is_set())
                stream.close()

            continue_stream.set()
            scrubbed = False
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                # StaticPool shares the worker's physical connection. Observe
                # only committed state; closing an unlocked reader Session can
                # otherwise roll back the worker or see half of its flush.
                with _SQLITE_CHECKPOINT_LOCK, self.SessionLocal() as db:
                    run = db.get(AIAgentRun, "agent_run-transient-stream-disconnect")
                    if run is not None and run.conversation_id is None:
                        scrubbed = True
                        self.assertIsNone(run.message_id)
                        self.assertEqual(run.input_summary, "")
                        self.assertEqual(run.output_summary, "")
                        self.assertEqual(run.input, {})
                        self.assertEqual(run.output, {})
                        self.assertEqual(run.tool_calls, [])
                        self.assertEqual(db.query(AIConversation).count(), 0)
                        break
                threading.Event().wait(0.02)

            self.assertTrue(scrubbed, "background worker did not scrub transient history after disconnect")

        def test_ai_workspace_persists_live_delta_before_publication(self) -> None:
            first_delta_persisted = threading.Event()
            continue_stream = threading.Event()
            provider = BlockingStreamingChatProvider(first_delta_persisted, continue_stream)
            captured: dict[str, str | int] = {}
            errors: list[BaseException] = []

            def consume_stream() -> None:
                try:
                    with patch_ai_workspace_provider(provider):
                        with self.client.stream(
                            "POST",
                            "/api/ai/chat/stream",
                            json={"message": "随便聊聊", "client_run_id": "agent_run-live-persist-test"},
                        ) as response:
                            captured["status_code"] = response.status_code
                            captured["body"] = "".join(response.iter_text())
                except BaseException as exc:
                    errors.append(exc)

            thread = threading.Thread(target=consume_stream)
            thread.start()
            try:
                self.assertTrue(first_delta_persisted.wait(timeout=5))
                with self.SessionLocal() as db:
                    run = db.get(AIAgentRun, "agent_run-live-persist-test")
                    self.assertIsNotNone(run)
                    assert run is not None
                    conversation = db.get(AIConversation, run.conversation_id)
                    self.assertIsNotNone(conversation)
                    assert conversation is not None
                    message = db.scalar(
                        select(AIMessage).where(AIMessage.run_id == run.id, AIMessage.role == "assistant")
                    )
                    self.assertIsNotNone(message)
                    assert message is not None
                    self.assertEqual(message.status, "running")
                    self.assertEqual(message.content, "第一段")
                    self.assertEqual(
                        [(part["type"], part.get("text")) for part in message.parts],
                        [("text", "第一段")],
                    )
                    self.assertGreater(message.timeline_position, 0)
                    self.assertGreater(message.snapshot_sequence, message.timeline_position)
                    visible_events = list(
                        db.scalars(
                            select(AIConversationEvent)
                            .where(AIConversationEvent.conversation_id == conversation.id)
                            .order_by(AIConversationEvent.sequence.asc())
                        )
                    )
                    self.assertEqual(
                        [event.event_type for event in visible_events[:3]],
                        ["message.created", "message.created", "part.appended"],
                    )
                    self.assertEqual(conversation.last_run_status, "running")
                    self.assertEqual(conversation.context.get("activeRunId"), run.id)

                messages_response = self.client.get(f"/api/ai/conversations/{conversation.id}/messages")
                self.assertEqual(messages_response.status_code, 200, messages_response.text)
                live_messages = messages_response.json()["messages"]
                assistant_messages = [message for message in live_messages if message["role"] == "assistant"]
                self.assertEqual(len(assistant_messages), 1)
                self.assertEqual(assistant_messages[0]["content"], "第一段")
                self.assertEqual(assistant_messages[0]["status"], "running")
                self.assertFalse(assistant_messages[0]["metadata"].get("liveStreaming", False))

                continue_stream.set()
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
                self.assertFalse(errors)
                self.assertEqual(captured.get("status_code"), 200)
                self.assertIn("event: response", str(captured.get("body") or ""))
                with self.SessionLocal() as db:
                    run = db.get(AIAgentRun, "agent_run-live-persist-test")
                    assert run is not None
                    conversation = db.get(AIConversation, run.conversation_id)
                    assert conversation is not None
                    message = db.scalar(
                        select(AIMessage).where(AIMessage.run_id == run.id, AIMessage.role == "assistant")
                    )
                    assert message is not None
                    self.assertEqual(message.content, "第一段第二段")
                    self.assertEqual(message.status, "completed")
                    self.assertNotIn("liveStreaming", message.message_metadata or {})
                    self.assertNotIn("liveTextPartIds", message.message_metadata or {})
                    self.assertNotIn("activeRunId", conversation.context or {})
                    self.assertEqual(conversation.last_run_status, "completed")
                    visible_events = list(
                        db.scalars(
                            select(AIConversationEvent)
                            .where(AIConversationEvent.conversation_id == conversation.id)
                            .order_by(AIConversationEvent.sequence.asc())
                        )
                    )
                    self.assertEqual(visible_events[-1].event_type, "run.terminal")
                    self.assertEqual(message.snapshot_sequence, conversation.timeline_version)
                    self.assertEqual(visible_events[-1].sequence, conversation.timeline_version)
                messages_response = self.client.get(f"/api/ai/conversations/{conversation.id}/messages")
                self.assertEqual(messages_response.status_code, 200, messages_response.text)
                final_messages = messages_response.json()["messages"]
                assistant_messages = [message for message in final_messages if message["role"] == "assistant"]
                self.assertEqual(len(assistant_messages), 1)
                self.assertEqual(assistant_messages[0]["content"], "第一段第二段")
                self.assertEqual(assistant_messages[0]["status"], "completed")
                self.assertFalse(assistant_messages[0]["metadata"].get("liveStreaming", False))
            finally:
                pass
                continue_stream.set()
                thread.join(timeout=5)

        def test_fast_approval_before_original_response_does_not_restore_pending(self) -> None:
            draft_published = threading.Event()
            continue_stream = threading.Event()
            provider = BlockingProgressiveRecipeDraftProvider(draft_published, continue_stream)
            captured: dict[str, str | int] = {}
            errors: list[BaseException] = []

            def consume_stream() -> None:
                try:
                    with patch_ai_workspace_provider(provider):
                        with self.client.stream(
                            "POST",
                            "/api/ai/chat/stream",
                            json={"message": "生成番茄鸡蛋面菜谱", "client_run_id": "agent_run-fast-approval-before-final"},
                        ) as response:
                            captured["status_code"] = response.status_code
                            captured["body"] = "".join(response.iter_text())
                except BaseException as exc:
                    errors.append(exc)

            thread = threading.Thread(target=consume_stream)
            thread.start()
            try:
                self.assertTrue(draft_published.wait(timeout=5))
                with self.SessionLocal() as db:
                    approval = db.scalar(
                        select(AIApprovalRequest).where(AIApprovalRequest.run_id == "agent_run-fast-approval-before-final")
                    )
                    self.assertIsNotNone(approval)
                    assert approval is not None
                    approval_id = approval.id
                    conversation_id = approval.conversation_id
                    draft_version = approval.draft_version
                    values = approval.initial_values

                decision_response = self.client.post(
                    f"/api/ai/conversations/{conversation_id}/approvals/{approval_id}/decision",
                    json={"decision": "approved", "draft_version": draft_version, "values": values},
                )
                self.assertEqual(decision_response.status_code, 200, decision_response.text)
                self.assertEqual(decision_response.json()["approval"]["status"], "approved")

                continue_stream.set()
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
                self.assertFalse(errors)
                self.assertEqual(captured.get("status_code"), 200)
                response_event = _response_event(str(captured.get("body") or ""))
                approval_parts = [
                    part
                    for part in response_event["message"]["parts"]
                    if part.get("type") == "approval_request" and part.get("approval", {}).get("id") == approval_id
                ]
                self.assertEqual(len(approval_parts), 1)
                self.assertEqual(approval_parts[0]["approval"]["status"], "approved")
                self.assertEqual(response_event["included"]["approvals"][0]["status"], "approved")
                with self.SessionLocal() as db:
                    message = db.scalar(select(AIMessage).where(AIMessage.run_id == "agent_run-fast-approval-before-final"))
                    self.assertIsNotNone(message)
                    assert message is not None
                    stored_approval_parts = [
                        part
                        for part in message.parts
                        if part.get("type") == "approval_request" and part.get("approval", {}).get("id") == approval_id
                    ]
                    self.assertEqual(len(stored_approval_parts), 1)
                    self.assertEqual(stored_approval_parts[0]["approval"]["status"], "approved")
            finally:
                pass
                continue_stream.set()
                thread.join(timeout=5)

        def test_ai_workspace_live_overlay_keeps_activity_before_persisted_approval(self) -> None:
            run_id = "agent-run-overlay-activity-order"
            conversation_id = "conversation-overlay-activity-order"
            message_id = "message-overlay-activity-order"
            with self.SessionLocal() as db:
                conversation = AIConversation(
                    id=conversation_id,
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                    visibility=AIConversationVisibility.PRIVATE,
                    prompt="更新食材档案",
                    response="",
                    context={"workspace": True},
                    title="更新食材档案",
                    status="active",
                    last_run_status="running",
                    created_by=self.user.id,
                )
                message = AIMessage(
                    id=message_id,
                    family_id=self.family.id,
                    conversation_id=conversation_id,
                    role="assistant",
                    content="",
                    content_type="parts",
                    parts=[
                        {
                            "id": "approval-part-overlay",
                            "type": "approval_request",
                            "approval": {
                                "id": "approval-overlay",
                                "conversation_id": conversation_id,
                                "message_id": message_id,
                                "run_id": run_id,
                                "draft_id": "draft-overlay",
                                "draft_version": 1,
                                "draft_schema_version": "ingredient_profile_operation.v1",
                                "approval_type": "ingredient_profile.create",
                                "status": "pending",
                                "title": "确认更新食材档案",
                                "instruction": "确认后会更新当前家庭的食材档案。",
                                "approve_label": "确认更新",
                                "reject_label": "暂不更新",
                                "require_reject_comment": False,
                                "field_schema": [],
                                "initial_values": {},
                                "submitted_values": {},
                                "created_at": utcnow().isoformat(),
                            },
                        }
                    ],
                    run_id=run_id,
                    status="waiting_approval",
                    message_metadata={},
                    created_by=self.user.id,
                )
                db.add_all([conversation, message])
                db.commit()

            try:
                response = self.client.get(f"/api/ai/conversations/{conversation_id}/messages")
                self.assertEqual(response.status_code, 200, response.text)
                assistant_message = next(message for message in response.json()["messages"] if message["id"] == message_id)
                part_types = [part["type"] for part in assistant_message["parts"]]
                self.assertIn("approval_request", part_types)
            finally:
                pass

        def test_ai_workspace_live_overlay_preserves_resolved_approval_result_position(self) -> None:
            run_id = "agent-run-overlay-approval-result-order"
            conversation_id = "conversation-overlay-approval-result-order"
            message_id = "message-overlay-approval-result-order"
            result_part = {
                "id": "operation-result-part-overlay",
                "type": "result_card",
                "card": {
                    "id": "operation-result:approval-overlay-approved",
                    "type": "operation_result",
                    "title": "已创建菜谱",
                    "data": {
                        "approvalId": "approval-overlay-approved",
                        "actionSummary": "白切鸡已写入菜谱库。",
                        "entityCount": 1,
                        "entityCountLabel": "1 个菜谱",
                        "workspaceLabel": "菜谱库",
                        "workspaceHint": "可前往菜谱库查看",
                    },
                },
            }
            with self.SessionLocal() as db:
                conversation = AIConversation(
                    id=conversation_id,
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                    visibility=AIConversationVisibility.PRIVATE,
                    prompt="生成菜谱",
                    response="",
                    context={"workspace": True},
                    title="生成菜谱",
                    status="active",
                    last_run_status="running",
                    created_by=self.user.id,
                )
                message = AIMessage(
                    id=message_id,
                    family_id=self.family.id,
                    conversation_id=conversation_id,
                    role="assistant",
                    content="菜谱草稿已经生成，请确认。",
                    content_type="parts",
                    parts=[
                        {"id": "text-before-approval", "type": "text", "text": "菜谱草稿已经生成，请确认。"},
                        {
                            "id": "draft-part-overlay",
                            "type": "draft",
                            "draft": {
                                "id": "draft-overlay-approved",
                                "conversation_id": conversation_id,
                                "message_id": message_id,
                                "run_id": run_id,
                                "draft_type": "recipe",
                                "payload": {"draftType": "recipe", "schemaVersion": "recipe_operation.v1", "action": "create", "payload": {"title": "白切鸡"}},
                                "preview_summary": "白切鸡",
                                "status": "confirmed",
                                "version": 1,
                                "schema_version": "recipe_operation.v1",
                                "validation_errors": [],
                                "expires_at": None,
                                "created_at": utcnow().isoformat(),
                                "updated_at": utcnow().isoformat(),
                            },
                        },
                        {
                            "id": "approval-part-overlay",
                            "type": "approval_request",
                            "approval": {
                                "id": "approval-overlay-approved",
                                "conversation_id": conversation_id,
                                "message_id": message_id,
                                "run_id": run_id,
                                "draft_id": "draft-overlay-approved",
                                "draft_version": 1,
                                "draft_schema_version": "recipe_operation.v1",
                                "approval_type": "recipe.create",
                                "status": "approved",
                                "decision": "approved",
                                "title": "确认创建菜谱",
                                "instruction": "确认后会创建菜谱。",
                                "approve_label": "创建菜谱",
                                "reject_label": "暂不创建",
                                "require_reject_comment": False,
                                "field_schema": [],
                                "initial_values": {},
                                "submitted_values": {},
                                "created_at": utcnow().isoformat(),
                            },
                        },
                        result_part,
                    ],
                    run_id=run_id,
                    status="running",
                    message_metadata={},
                    created_by=self.user.id,
                )
                db.add_all([conversation, message])
                db.commit()

            try:
                response = self.client.get(f"/api/ai/conversations/{conversation_id}/messages")
                self.assertEqual(response.status_code, 200, response.text)
                assistant_message = next(message for message in response.json()["messages"] if message["id"] == message_id)
                part_ids = [part["id"] for part in assistant_message["parts"]]
                self.assertLess(part_ids.index("approval-part-overlay"), part_ids.index("operation-result-part-overlay"))
                self.assertEqual(part_ids.count("operation-result-part-overlay"), 1)
                self.assertIn("approval-part-overlay", part_ids)
            finally:
                pass

        def test_ai_workspace_live_overlay_does_not_replace_completed_message(self) -> None:
            conversation_id = "conversation-live-overlay-completed"
            run_id = "run-live-overlay-completed"
            message_id = "message-live-overlay-completed"
            with self.SessionLocal() as db:
                conversation = AIConversation(
                    id=conversation_id,
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                    visibility=AIConversationVisibility.PRIVATE,
                    prompt="已完成会话",
                    response="已完成",
                    context={"workspace": True},
                    title="已完成会话",
                    status="active",
                    last_run_status="completed",
                    created_by=self.user.id,
                )
                message = AIMessage(
                    id=message_id,
                    family_id=self.family.id,
                    conversation_id=conversation_id,
                    role="assistant",
                    content="这是持久化完成消息。",
                    content_type="parts",
                    parts=[{"id": "text-completed", "type": "text", "text": "这是持久化完成消息。"}],
                    run_id=run_id,
                    status="completed",
                    message_metadata={},
                    created_by=self.user.id,
                )
                db.add_all([conversation, message])
                db.commit()

            response = self.client.get(f"/api/ai/conversations/{conversation_id}/messages")
            self.assertEqual(response.status_code, 200, response.text)
            assistant_message = next(message for message in response.json()["messages"] if message["id"] == message_id)
            self.assertEqual(assistant_message["status"], "completed")
            self.assertEqual([part["id"] for part in assistant_message["parts"]], ["text-completed"])

        def test_graph_stream_worker_receives_bind_not_main_session(self) -> None:
            runner = WorkspaceHarnessRunner.__new__(WorkspaceHarnessRunner)
            runner._direct_stream_sink = None
            runner.provider = object()
            main_thread_id = threading.get_ident()
            db_bind = object()

            class FakeSession:
                called_thread_id: int | None = None

                def get_bind(self):
                    self.called_thread_id = threading.get_ident()
                    return db_bind

            fake_db = FakeSession()
            runner.db = fake_db
            captured: dict[str, Any] = {}

            def fake_worker(**kwargs):
                captured.update(kwargs)
                kwargs["event_queue"].put(kwargs["stream_done_marker"])

            with patch("app.ai.harness.workspace_runner.consume_stream_graph_worker", side_effect=fake_worker):
                stream = runner._stream_harness_events(
                    lambda _runner: iter(()),
                    handle_update=lambda _runner, _update: iter(()),
                    seen_event_ids=set(),
                    on_disconnect=lambda: None,
                )
                self.assertEqual(list(stream), [])

            self.assertEqual(fake_db.called_thread_id, main_thread_id)
            self.assertIs(captured["db_bind"], db_bind)
            self.assertNotIn("db", captured)

        def test_graph_stream_disconnect_continues_worker_without_blocking_close(self) -> None:
            runner = WorkspaceHarnessRunner.__new__(WorkspaceHarnessRunner)
            runner._direct_stream_sink = None
            runner.db = SimpleNamespace(commit=lambda: None, rollback=lambda: None)
            continue_stream = threading.Event()
            graph_finished = threading.Event()
            disconnected = threading.Event()
            close_finished = threading.Event()

            def graph_stream():
                yield ("updates", {"step": 1})
                continue_stream.wait(timeout=2)
                graph_finished.set()

            def handle_update(_update):
                yield "progress", {
                    "id": "event-disconnect-progress",
                    "type": "tool",
                    "internal_code": "recipe.create_draft",
                    "user_message": "生成「菜谱确认表单」",
                    "status": "running",
                }

            stream = runner._stream_harness_events(
                lambda _runner: graph_stream(),
                handle_update=lambda _runner, update: handle_update(update),
                seen_event_ids=set(),
                on_disconnect=disconnected.set,
                runner_factory=lambda: runner,
            )
            self.assertEqual(next(stream)[0], "progress")

            closer = threading.Thread(target=lambda: (stream.close(), close_finished.set()))
            closer.start()
            self.assertTrue(disconnected.wait(timeout=1))
            self.assertTrue(close_finished.wait(timeout=1))
            self.assertFalse(graph_finished.is_set())
            continue_stream.set()
            self.assertTrue(graph_finished.wait(timeout=1))
            closer.join(timeout=1)

        def test_ai_conversation_history_orders_by_latest_message_time(self) -> None:
            with self.SessionLocal() as db:
                older_active = AIConversation(
                    id="conversation-older-active",
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                    visibility=AIConversationVisibility.PRIVATE,
                    prompt="旧会话刚回复",
                    response="",
                    context={"workspace": True},
                    title="旧会话刚回复",
                    status="active",
                    created_at=datetime(2026, 5, 1, 8, 0, 0),
                    last_message_at=datetime(2026, 6, 1, 8, 0, 0),
                    last_run_status="completed",
                    created_by=self.user.id,
                )
                newer_inactive = AIConversation(
                    id="conversation-newer-inactive",
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                    visibility=AIConversationVisibility.PRIVATE,
                    prompt="新建但无新消息",
                    response="",
                    context={"workspace": True},
                    title="新建但无新消息",
                    status="active",
                    created_at=datetime(2026, 5, 20, 8, 0, 0),
                    last_message_at=datetime(2026, 5, 20, 8, 0, 0),
                    last_run_status="completed",
                    created_by=self.user.id,
                )
                db.add_all([newer_inactive, older_active])
                db.commit()

            response = self.client.get("/api/ai/conversations")
            self.assertEqual(response.status_code, 200, response.text)
            ids = [item["id"] for item in response.json()]
            self.assertLess(ids.index("conversation-older-active"), ids.index("conversation-newer-inactive"))

        def test_ai_workspace_phase4_streams_progress_and_final_response(self) -> None:
            with self.client.stream(
                "POST",
                "/api/ai/chat/stream",
                json={"message": "今日吃什么？", "quick_task": "today_recommendation", "client_run_id": "agent_run-client-test"},
            ) as response:
                self.assertEqual(response.status_code, 200)
                body = "".join(response.iter_text())
            self.assertIn("event: progress", body)
            self.assertIn("event: message_part", body)
            self.assertIn("调用「餐食安排」技能", body)
            self.assertIn("调用「家庭库存」", body)
            self.assertIn("agent_run-client-test", body)
            self.assertIn("event: message_delta", body)
            self.assertIn("我先看一下库存、菜谱和最近餐食。", body)
            self.assertIn("我按当前库存和最近餐食整理了今天的建议。", body)
            self.assertNotIn("<structured_result>", body)
            self.assertNotIn("读取上下文：inventory.read", body)
            self.assertNotIn("餐食安排执行完成", body)
            self.assertLess(body.index("我先看一下库存、菜谱和最近餐食。"), body.index("调用「家庭库存」"))
            self.assertLess(body.index("调用「家庭库存」"), body.index("我按当前库存和最近餐食整理了今天的建议。"))
            self.assertLess(body.index("调用「餐食安排」技能"), body.index("调用「家庭库存」"))
            self.assertLess(body.index("调用「餐食安排」技能"), body.index("event: response"))
            self.assertIn("event: response", body)
            self.assertIn("workspace_orchestrator", body)
            response_event = _response_event(body)
            parts = response_event["message"]["parts"]
            part_types = [part["type"] for part in parts]
            self.assertIn("run_activity", part_types)
            self.assertLess(part_types.index("run_activity"), part_types.index("text"))
            self.assertEqual(
                [part["type"] for part in parts[:3]],
                ["run_activity", "text", "run_activity"],
            )
            text_parts = [part["text"].strip() for part in parts if part["type"] == "text"]
            self.assertEqual(text_parts[:2], ["我先看一下库存、菜谱和最近餐食。", "我按当前库存和最近餐食整理了今天的建议。"])
            events_response = self.client.get("/api/ai/runs/agent_run-client-test/events")
            self.assertEqual(events_response.status_code, 200)
            event_messages = [event["user_message"] for event in events_response.json()]
            self.assertIn("调用「餐食安排」技能", event_messages)
            self.assertIn("已读取可用库存 1 项", event_messages)
            self.assertNotIn("餐食安排执行完成", event_messages)

        def test_ai_workspace_phase4_streams_draft_progress_before_approval_response(self) -> None:
            with self.client.stream(
                "POST",
                "/api/ai/chat/stream",
                json={"message": "安排三天晚餐", "client_run_id": "agent_run-draft-stream-test"},
            ) as response:
                self.assertEqual(response.status_code, 200)
                body = "".join(response.iter_text())
            self.assertIn("event: progress", body)
            self.assertIn("event: message_part", body)
            self.assertIn("调用「餐食安排」技能", body)
            self.assertIn("调用「家庭库存」", body)
            self.assertIn("生成「餐食计划确认表单」", body)
            self.assertIn("event: message_delta", body)
            self.assertIn("我先看一下临期食材和最近餐食。", body)
            self.assertNotIn("我生成了 3 条餐食计划草稿。", body)
            self.assertNotIn("<structured_result>", body)
            self.assertNotIn("正在生成餐食计划结构化结果", body)
            self.assertNotIn("餐食计划：已准备草稿", body)
            self.assertNotIn("餐食安排执行完成", body)
            self.assertLess(body.index("我先看一下临期食材和最近餐食。"), body.index("调用「家庭库存」"))
            self.assertLess(body.index("调用「餐食安排」技能"), body.index("调用「家庭库存」"))
            self.assertLess(body.index("调用「家庭库存」"), body.index("生成「餐食计划确认表单」"))
            self.assertLess(body.index("调用「餐食安排」技能"), body.index("event: response"))
            self.assertIn("waiting_approval", body)
            self.assertIn("meal_plan.apply", body)
            events = _sse_events(body)
            draft_activity_events = [
                data
                for event_name, data in events
                if event_name == "message_part"
                and data.get("part", {}).get("type") == "run_activity"
                and data.get("part", {}).get("activity", {}).get("internal_code") == "meal_plan.create_draft"
            ]
            self.assertEqual(draft_activity_events[0]["part"]["activity"]["status"], "running")
            self.assertEqual(draft_activity_events[-1]["part"]["activity"]["status"], "completed")
            first_approval_event_index = next(
                index
                for index, (event_name, data) in enumerate(events)
                if event_name == "message_part" and data.get("part", {}).get("type") == "approval_request"
            )
            self.assertLess(
                next(index for index, item in enumerate(events) if item[1] in draft_activity_events),
                first_approval_event_index,
            )
            response_event = _response_event(body)
            parts = response_event["message"]["parts"]
            text_parts = [part["text"].strip() for part in parts if part["type"] == "text"]
            self.assertEqual(text_parts, ["我先看一下临期食材和最近餐食。"])
            self.assertLess(
                next(index for index, part in enumerate(parts) if part.get("text", "").startswith("我先看一下临期食材")),
                next(index for index, part in enumerate(parts) if part.get("activity", {}).get("user_message") == "已读取临期库存 1 项"),
            )
            self.assertLess(
                next(index for index, part in enumerate(parts) if part.get("activity", {}).get("user_message") == "生成「餐食计划确认表单」"),
                next(index for index, part in enumerate(parts) if part.get("type") == "approval_request"),
            )
            events_response = self.client.get("/api/ai/runs/agent_run-draft-stream-test/events")
            self.assertEqual(events_response.status_code, 200)
            event_messages = [event["user_message"] for event in events_response.json()]
            self.assertIn("调用「餐食安排」技能", event_messages)
            self.assertIn("已读取临期库存 1 项", event_messages)
            self.assertIn("生成「餐食计划确认表单」", event_messages)
            self.assertNotIn("餐食安排执行完成", event_messages)

        def test_ai_workspace_streams_previewed_tool_name_as_single_activity(self) -> None:
            with patch_ai_workspace_provider(PreviewedRecipeDraftProvider()):
                with self.client.stream(
                    "POST",
                    "/api/ai/chat/stream",
                    json={"message": "生成一个番茄鸡蛋面菜谱", "client_run_id": "agent_run-preview-tool-name"},
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    body = "".join(response.iter_text())

            events = _sse_events(body)
            draft_activity_events = [
                data
                for event_name, data in events
                if event_name == "message_part"
                and data.get("part", {}).get("type") == "run_activity"
                and data.get("part", {}).get("activity", {}).get("internal_code") == "recipe.create_draft"
            ]
            self.assertEqual(draft_activity_events[0]["part"]["activity"]["status"], "running")
            self.assertEqual(draft_activity_events[-1]["part"]["activity"]["status"], "completed")
            self.assertEqual(
                len({event["part"]["activity"]["id"] for event in draft_activity_events}),
                1,
            )
            approval_index = next(
                index
                for index, (event_name, data) in enumerate(events)
                if event_name == "message_part" and data.get("part", {}).get("type") == "approval_request"
            )
            first_draft_activity_index = next(index for index, item in enumerate(events) if item[1] in draft_activity_events)
            self.assertLess(first_draft_activity_index, approval_index)

        def test_ai_workspace_stops_after_first_draft_before_approval(self) -> None:
            provider = ProgressiveMultiDraftProvider()
            with patch_ai_workspace_provider(provider):
                with self.client.stream(
                    "POST",
                    "/api/ai/chat/stream",
                    json={"message": "安排晚餐并列购物清单", "client_run_id": "agent_run-progressive-drafts"},
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    body = "".join(response.iter_text())

            self.assertEqual(provider.active_calls, 1)
            events = _sse_events(body)
            approval_part_events = [
                data
                for event_name, data in events
                if event_name == "message_part"
                and data.get("part", {}).get("type") == "approval_request"
            ]
            self.assertEqual(len(approval_part_events), 1)
            self.assertLess(body.index('"type": "approval_request"'), body.index("event: response"))
            self.assertEqual(
                [item["part"]["approval"]["approval_type"] for item in approval_part_events],
                ["meal_plan.apply"],
            )
            response_event = _response_event(body)
            parts = response_event["message"]["parts"]
            approval_parts = [part for part in parts if part.get("type") == "approval_request"]
            draft_parts = [part for part in parts if part.get("type") == "draft"]
            self.assertEqual(len(approval_parts), 1)
            self.assertEqual(len(draft_parts), 1)
            self.assertEqual(response_event["message"]["status"], "waiting_approval")
            self.assertEqual(response_event["run"]["status"], "waiting_approval")
            self.assertEqual(len(response_event["included"]["drafts"]), 1)
            self.assertEqual(len(response_event["included"]["approvals"]), 1)
            with self.SessionLocal() as db:
                drafts = list(db.scalars(select(AITaskDraft).where(AITaskDraft.source_run_id == "agent_run-progressive-drafts")))
                approvals = list(db.scalars(select(AIApprovalRequest).where(AIApprovalRequest.run_id == "agent_run-progressive-drafts")))
                self.assertEqual(len(drafts), 1)
                self.assertEqual(len(approvals), 1)
                conversation = db.get(AIConversation, response_event["conversation_id"])
                self.assertIsNotNone(conversation)
                assert conversation is not None
                self.assertNotIn("afterApproval", drafts[0].ai_metadata)
                self.assertNotIn("continuation", drafts[0].ai_metadata)

        def test_approved_draft_without_continuation_returns_provider_followup(self) -> None:
            provider = ProviderFollowupAfterDraftProvider()
            with patch_ai_workspace_provider(provider):
                initial_response = self.client.post(
                    "/api/ai/chat",
                    json={
                        "message": "生成一个番茄鸡蛋面菜谱",
                        "client_run_id": "agent_run-no-continuation-approval",
                    },
                )
                self.assertEqual(initial_response.status_code, 200, initial_response.text)
                initial_data = initial_response.json()
                approval = initial_data["included"]["approvals"][0]

                with self.client.stream(
                    "POST",
                    f"/api/ai/conversations/{initial_data['conversation_id']}/approvals/{approval['id']}/decision/stream",
                    json={
                        "decision": "approved",
                        "draft_version": approval["draft_version"],
                        "values": approval["initial_values"],
                    },
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    body = "".join(response.iter_text())

            self.assertEqual(provider.calls, 1)
            self.assertEqual(provider.followup_calls, 1)
            self.assertNotIn("event: error", body)
            final_response = _response_event(body)
            self.assertEqual(final_response["run"]["status"], "completed")
            self.assertEqual(final_response["message"]["status"], "completed")
            text_parts = [
                str(part.get("text") or "")
                for part in final_response["message"]["parts"]
                if part.get("type") == "text"
            ]
            self.assertIn("确认后我已继续处理。", text_parts)
            delta_texts = [
                str(data.get("delta") or "")
                for event_name, data in _sse_events(body)
                if event_name == "message_delta"
            ]
            self.assertIn("确认后我已继续处理。", delta_texts)

        def test_ai_workspace_approval_resume_generates_next_draft(self) -> None:
            provider = ProgressiveMultiDraftProvider()
            with patch_ai_workspace_provider(provider):
                with self.client.stream(
                    "POST",
                    "/api/ai/chat/stream",
                    json={"message": "安排晚餐并列购物清单", "client_run_id": "agent_run-approval-resume-next-draft"},
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    body = "".join(response.iter_text())

            response_event = _response_event(body)
            approval = response_event["included"]["approvals"][0]
            # Attach typed workflow continuation so approving the meal_plan draft
            # resumes into shopping_list draft creation.
            with self.SessionLocal() as db:
                draft = db.get(AITaskDraft, approval["draft_id"])
                self.assertIsNotNone(draft)
                assert draft is not None
                draft.ai_metadata = {
                    "continuation": {
                        "version": 1,
                        "workflowId": "wf-meal-plan-to-log",
                        "stepKey": "meal-plan-approved",
                        "reasonCode": "post_approval_followup",
                        "nextSkillKey": "meal_plan",
                        "resumeSkillKey": "meal_log",
                        "stateSchema": "meal_plan_log.v1",
                        "state": {"goal": "根据这次确认结果继续生成餐食记录草稿。"},
                    },
                }
                db.commit()
            decision_response = self.client.post(
                f"/api/ai/conversations/{response_event['conversation_id']}/approvals/{approval['id']}/decision",
                json={
                    "decision": "approved",
                    "draft_version": approval["draft_version"],
                    "values": approval["initial_values"],
                },
            )
            self.assertEqual(decision_response.status_code, 200, decision_response.text)
            with patch_ai_workspace_provider(provider):
                with self.client.stream(
                    "POST",
                    f"/api/ai/conversations/{response_event['conversation_id']}/approvals/{approval['id']}/decision/stream",
                    json={
                        "decision": "approved",
                        "draft_version": approval["draft_version"],
                        "values": approval["initial_values"],
                    },
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    resume_body = "".join(response.iter_text())

            self.assertEqual(provider.active_calls, 2)
            self.assertIn("已确认餐食计划。接下来我根据已确认的餐食计划生成餐食记录草稿。", resume_body)
            self.assertNotIn("如果还有", resume_body)
            self.assertNotIn("你也可以", resume_body)
            self.assertIn("生成「餐食记录确认表单」", resume_body)
            resume_events = _sse_events(resume_body)
            approval_result_index = next(
                index
                for index, (event_name, data) in enumerate(resume_events)
                if event_name == "message_part"
                and data.get("part", {}).get("type") == "approval_request"
                and data.get("part", {}).get("approval", {}).get("id") == approval["id"]
                and data.get("part", {}).get("approval", {}).get("status") == "approved"
            )
            result_part_index = next(
                index
                for index, (event_name, data) in enumerate(resume_events)
                if event_name == "message_part"
                and data.get("part", {}).get("type") == "result_card"
                and data.get("part", {}).get("card", {}).get("type") == "operation_result"
                and data.get("part", {}).get("card", {}).get("data", {}).get("approvalId") == approval["id"]
            )
            followup_text_index = next(
                index
                for index, (event_name, data) in enumerate(resume_events)
                if event_name == "message_delta"
                and "接下来我根据已确认的餐食计划生成餐食记录草稿。" in data.get("delta", "")
            )
            next_draft_activity_index = next(
                index
                for index, (event_name, data) in enumerate(resume_events)
                if event_name == "message_part"
                and data.get("part", {}).get("type") == "run_activity"
                and data.get("part", {}).get("activity", {}).get("user_message") == "生成「餐食记录确认表单」"
            )
            next_approval_index = next(
                index
                for index, (event_name, data) in enumerate(resume_events)
                if event_name == "message_part"
                and data.get("part", {}).get("type") == "approval_request"
                and data.get("part", {}).get("approval", {}).get("approval_type") == "meal_log.create"
            )
            self.assertLess(approval_result_index, result_part_index)
            self.assertLess(approval_result_index, followup_text_index)
            self.assertLess(result_part_index, followup_text_index)
            self.assertLess(result_part_index, next_draft_activity_index)
            self.assertLess(next_draft_activity_index, next_approval_index)
            self.assertLess(
                resume_body.index("接下来我根据已确认的餐食计划生成餐食记录草稿。"),
                resume_body.index("生成「餐食记录确认表单」"),
            )
            self.assertIn("meal_log.create", resume_body)
            resume_response = _response_event(resume_body)
            self.assertEqual(resume_response["message"]["status"], "waiting_approval")
            self.assertEqual(resume_response["run"]["status"], "waiting_approval")
            self.assertEqual(len(resume_response["included"]["drafts"]), 2)
            self.assertEqual(len(resume_response["included"]["approvals"]), 2)
            pending_approvals = [
                approval
                for approval in resume_response["included"]["approvals"]
                if approval["status"] == "pending"
            ]
            self.assertEqual([approval["approval_type"] for approval in pending_approvals], ["meal_log.create"])
            resume_parts = resume_response["message"]["parts"]
            self.assertEqual(
                [part["text"].strip() for part in resume_parts if part.get("type") == "text"],
                [
                    "我先生成餐食计划草稿，确认后再继续记录餐食。",
                    "已确认餐食计划。接下来我根据已确认的餐食计划生成餐食记录草稿。",
                ],
            )
            self.assertLess(
                next(index for index, part in enumerate(resume_parts) if part.get("text", "").startswith("已确认餐食计划")),
                next(index for index, part in enumerate(resume_parts) if part.get("activity", {}).get("user_message") == "生成「餐食记录确认表单」"),
            )
            self.assertLess(
                next(index for index, part in enumerate(resume_parts) if part.get("activity", {}).get("user_message") == "生成「餐食记录确认表单」"),
                next(index for index, part in enumerate(resume_parts) if part.get("approval", {}).get("approval_type") == "meal_log.create"),
            )
            with self.SessionLocal() as db:
                drafts = list(db.scalars(select(AITaskDraft).where(AITaskDraft.source_run_id == "agent_run-approval-resume-next-draft")))
                approvals = list(db.scalars(select(AIApprovalRequest).where(AIApprovalRequest.run_id == "agent_run-approval-resume-next-draft")))
                self.assertEqual(len(drafts), 2)
                self.assertEqual(len(approvals), 2)
                conversation = db.get(AIConversation, response_event["conversation_id"])
                self.assertIsNotNone(conversation)
                assert conversation is not None
                self.assertNotIn("resumeAfterApproval", conversation.context or {})

        def test_ai_workspace_stream_approval_commits_image_job_before_resume_finishes(self) -> None:
            with self.SessionLocal() as db:
                configure_family_image_generation(
                    db,
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                )
                db.commit()

            with patch_ai_workspace_provider(PreviewedRecipeDraftProvider()):
                with self.client.stream(
                    "POST",
                    "/api/ai/chat/stream",
                    json={"message": "创建番茄鸡蛋面菜谱", "client_run_id": "agent_run-approval-image-early-commit"},
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    body = "".join(response.iter_text())

            response_event = _response_event(body)
            approval = response_event["included"]["approvals"][0]
            # Attach typed continuation so approval resume enters the follow-up turn.
            with self.SessionLocal() as db:
                draft = db.get(AITaskDraft, approval["draft_id"])
                self.assertIsNotNone(draft)
                assert draft is not None
                draft.ai_metadata = {
                    "continuation": {
                        "version": 1,
                        "workflowId": "wf-recipe-image-followup",
                        "stepKey": "recipe-approved",
                        "reasonCode": "post_approval_followup",
                        "nextSkillKey": "recipe_draft",
                        "resumeSkillKey": "recipe_draft",
                        "stateSchema": "recipe_followup.v1",
                        "state": {"goal": "确认后继续处理图片生成任务。"},
                    },
                }
                db.commit()

            approval_commit_persisted = threading.Event()
            resume_started = threading.Event()
            continue_resume = threading.Event()
            provider = BlockingApprovalResumeProvider(
                approval_commit_persisted,
                resume_started,
                continue_resume,
            )
            captured: dict[str, str | int] = {}
            errors: list[BaseException] = []
            original_commit = WorkspaceHarnessRunner._commit_stream_checkpoint

            def spy_commit(runner: WorkspaceHarnessRunner, state: dict, *, run_status: str) -> bool:
                persisted = original_commit(runner, state, run_status=run_status)
                if persisted and state.get("run_id") == response_event["run"]["id"] and run_status == "running":
                    approval_commit_persisted.set()
                return persisted

            def assert_recipe_image_job_committed() -> None:
                with self.SessionLocal() as db:
                    recipe = db.scalar(
                        select(Recipe).where(
                            Recipe.family_id == self.family.id,
                            Recipe.title == "番茄鸡蛋面",
                        )
                    )
                    self.assertIsNotNone(recipe)
                    assert recipe is not None
                    image_job = db.scalar(
                        select(AIImageGenerationJob).where(
                            AIImageGenerationJob.family_id == self.family.id,
                            AIImageGenerationJob.target_entity_type == "recipe",
                            AIImageGenerationJob.target_entity_id == recipe.id,
                        )
                    )
                    self.assertIsNotNone(image_job)
                    assert image_job is not None
                    self.assertEqual(image_job.status, "queued")
                    self.assertEqual(image_job.bind_status, "pending")
                    self.assertEqual(image_job.request_payload["entity_type"], "recipe")
                    approval_row = db.get(AIApprovalRequest, approval["id"])
                    self.assertIsNotNone(approval_row)
                    assert approval_row is not None
                    self.assertEqual(approval_row.status, "approved")

            def consume_decision_stream() -> None:
                try:
                    with patch_ai_workspace_provider(provider):
                        with patch.object(WorkspaceHarnessRunner, "_commit_stream_checkpoint", spy_commit):
                            with self.client.stream(
                                "POST",
                                f"/api/ai/conversations/{response_event['conversation_id']}/approvals/{approval['id']}/decision/stream",
                                json={
                                    "decision": "approved",
                                    "draft_version": approval["draft_version"],
                                    "values": approval["initial_values"],
                                },
                            ) as response:
                                captured["status_code"] = response.status_code
                                captured["body"] = "".join(response.iter_text())
                except BaseException as exc:
                    errors.append(exc)

            thread = threading.Thread(target=consume_decision_stream)
            thread.start()
            try:
                self.assertTrue(resume_started.wait(timeout=5))
                self.assertTrue(provider.commit_seen_at_resume_start)
                self.assertTrue(approval_commit_persisted.is_set())
                # Response headers can arrive while the stream is still open.
                self.assertNotIn("body", captured)
                self.assertTrue(thread.is_alive())
                self.assertFalse(errors)
                assert_recipe_image_job_committed()
            finally:
                continue_resume.set()
                thread.join(timeout=5)

            self.assertFalse(thread.is_alive())
            self.assertFalse(errors)
            self.assertEqual(captured.get("status_code"), 200)
            self.assertIn("event: response", str(captured.get("body") or ""))
            assert_recipe_image_job_committed()

        def test_ai_workspace_commit_gated_draft_waits_for_approval_before_next_action(self) -> None:
            provider = CommitGatedRecipeProvider()
            with patch_ai_workspace_provider(provider):
                with self.client.stream(
                    "POST",
                    "/api/ai/chat/stream",
                    json={"message": "创建红烧牛肉菜谱，然后安排到明天晚餐", "client_run_id": "agent_run-commit-gated"},
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    body = "".join(response.iter_text())

            self.assertEqual(provider.active_calls, 1)
            response_event = _response_event(body)
            self.assertEqual(response_event["message"]["status"], "waiting_approval")
            self.assertEqual(response_event["run"]["status"], "waiting_approval")
            self.assertEqual(len(response_event["included"]["drafts"]), 1)
            self.assertEqual(len(response_event["included"]["approvals"]), 1)
            approval_parts = [part for part in response_event["message"]["parts"] if part.get("type") == "approval_request"]
            self.assertEqual(len(approval_parts), 1)
            self.assertEqual(approval_parts[0]["approval"]["approval_type"], "recipe.create")
            with self.SessionLocal() as db:
                drafts = list(db.scalars(select(AITaskDraft).where(AITaskDraft.source_run_id == "agent_run-commit-gated")))
                approvals = list(db.scalars(select(AIApprovalRequest).where(AIApprovalRequest.run_id == "agent_run-commit-gated")))
                self.assertEqual([draft.draft_type for draft in drafts], ["recipe"])
                self.assertEqual(len(approvals), 1)

        def test_ai_workspace_repeated_read_tool_is_guarded(self) -> None:
            provider = RepeatedReadToolProvider()
            with patch_ai_workspace_provider(provider):
                with self.client.stream(
                    "POST",
                    "/api/ai/chat/stream",
                    json={"message": "反复检查库存", "client_run_id": "agent_run-repeated-read"},
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    body = "".join(response.iter_text())

            self.assertIsNotNone(provider.blocked_result)
            self.assertEqual(provider.blocked_result.get("code"), "tool_loop_detected")
            response_event = _response_event(body)
            self.assertEqual(response_event["run"]["status"], "completed")
            with self.SessionLocal() as db:
                run = db.get(AIAgentRun, "agent_run-repeated-read")
                self.assertIsNotNone(run)
                tool_calls = [record for record in (run.tool_calls or []) if record.get("name") == "inventory.read"]
                self.assertEqual(len(tool_calls), 2)

        def test_ai_workspace_non_stream_chat_returns_progressive_drafts_without_duplicates(self) -> None:
            provider = ProgressiveMultiDraftProvider()
            with patch_ai_workspace_provider(provider):
                response = self.client.post(
                    "/api/ai/chat",
                    json={"message": "安排晚餐并列购物清单", "client_run_id": "agent_run-progressive-drafts-non-stream"},
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(provider.active_calls, 1)
            data = response.json()
            self.assertEqual(data["run"]["status"], "waiting_approval")
            self.assertEqual(len(data["included"]["drafts"]), 1)
            self.assertEqual(len(data["included"]["approvals"]), 1)
            self.assertEqual(len([part for part in data["message"]["parts"] if part["type"] == "approval_request"]), 1)
            with self.SessionLocal() as db:
                drafts = list(db.scalars(select(AITaskDraft).where(AITaskDraft.source_run_id == "agent_run-progressive-drafts-non-stream")))
                approvals = list(db.scalars(select(AIApprovalRequest).where(AIApprovalRequest.run_id == "agent_run-progressive-drafts-non-stream")))
                self.assertEqual(len(drafts), 1)
                self.assertEqual(len(approvals), 1)

        def test_ai_workspace_progressive_draft_publish_dedupes_structured_retry(self) -> None:
            provider = RetrySameDraftProvider()
            with patch_ai_workspace_provider(provider):
                with self.client.stream(
                    "POST",
                    "/api/ai/chat/stream",
                    json={"message": "买一瓶牛奶", "client_run_id": "agent_run-progressive-draft-retry"},
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    body = "".join(response.iter_text())

            self.assertEqual(provider.calls, 1)
            response_event = _response_event(body)
            self.assertEqual(len(response_event["included"]["drafts"]), 1)
            self.assertEqual(len(response_event["included"]["approvals"]), 1)
            approval_part_events = [
                data
                for event_name, data in _sse_events(body)
                if event_name == "message_part"
                and data.get("part", {}).get("type") == "approval_request"
            ]
            self.assertEqual(len(approval_part_events), 1)
            with self.SessionLocal() as db:
                drafts = list(db.scalars(select(AITaskDraft).where(AITaskDraft.source_run_id == "agent_run-progressive-draft-retry")))
                approvals = list(db.scalars(select(AIApprovalRequest).where(AIApprovalRequest.run_id == "agent_run-progressive-draft-retry")))
                self.assertEqual(len(drafts), 1)
                self.assertEqual(len(approvals), 1)

        def test_ai_workspace_phase4_streams_fallback_model_deltas_before_final_response(self) -> None:
            with patch_ai_workspace_provider(StreamingChatProvider()):
                with self.client.stream(
                    "POST",
                    "/api/ai/chat/stream",
                    json={"message": "随便聊聊", "client_run_id": "agent_run-stream-test"},
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    body = "".join(response.iter_text())
            self.assertIn("event: message_delta", body)
            self.assertIn("第一段", body)
            self.assertIn("第二段", body)
            self.assertLess(body.index("第一段"), body.index("event: response"))
            self.assertIn("workspace_orchestrator", body)

        def test_ai_workspace_stream_failure_marks_run_failed(self) -> None:
            with patch_ai_workspace_provider(FailingStreamingChatProvider()):
                with self.client.stream(
                    "POST",
                    "/api/ai/chat/stream",
                    json={"message": "随便聊聊", "client_run_id": "agent_run-stream-failure-test"},
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    body = "".join(response.iter_text())

            self.assertIn("event: message_delta", body)
            self.assertIn('"status": "failed"', body)
            with self.SessionLocal() as db:
                run = db.get(AIAgentRun, "agent_run-stream-failure-test")
                self.assertIsNotNone(run)
                assert run is not None
                self.assertEqual(run.status, "failed")
                self.assertIn("stream broke", run.error or "")
                message = db.scalar(
                    select(AIMessage).where(
                        AIMessage.run_id == run.id,
                        AIMessage.role == "assistant",
                    )
                )
                self.assertIsNotNone(message)
                assert message is not None
                self.assertEqual(message.status, "failed")
                self.assertNotIn("liveStreaming", message.message_metadata or {})
                conversation = db.get(AIConversation, run.conversation_id)
                self.assertIsNotNone(conversation)
                assert conversation is not None
                self.assertNotIn("activeRunId", conversation.context or {})
                events = list(db.scalars(select(AIRunEvent).where(AIRunEvent.run_id == run.id)))
                self.assertEqual(events, [])

        def test_ai_workspace_provider_failure_after_approval_keeps_success_card(self) -> None:
            provider = ProviderFailureAfterApprovalProvider()
            with patch_ai_workspace_provider(provider):
                response = self.client.post(
                    "/api/ai/chat",
                    json={"message": "新增审批后失败测试食物"},
                )
                self.assertEqual(response.status_code, 200, response.text)
                initial = response.json()
                approval = initial["included"]["approvals"][0]
                # Attach typed continuation so approval resume runs the follow-up turn.
                with self.SessionLocal() as db:
                    draft = db.get(AITaskDraft, approval["draft_id"])
                    self.assertIsNotNone(draft)
                    assert draft is not None
                    draft.ai_metadata = {
                        "continuation": {
                            "version": 1,
                            "workflowId": "wf-food-failure-followup",
                            "stepKey": "food-approved",
                            "reasonCode": "post_approval_followup",
                            "nextSkillKey": "food_profile",
                            "resumeSkillKey": "food_profile",
                            "stateSchema": "food_followup.v1",
                            "state": {"goal": "确认后继续处理，随后给出简短总结。"},
                        },
                    }
                    db.commit()
                with self.client.stream(
                    "POST",
                    f"/api/ai/conversations/{initial['conversation_id']}/approvals/{approval['id']}/decision/stream",
                    json={
                        "decision": "approved",
                        "draft_version": approval["draft_version"],
                        "values": approval["initial_values"],
                    },
                ) as stream_response:
                    self.assertEqual(stream_response.status_code, 200)
                    body = "".join(stream_response.iter_text())

            self.assertEqual(provider.calls, 2)
            self.assertNotIn("AI 工作台暂时无法完成这次请求，请稍后重试。", body)
            response_event = _response_event(body)
            self.assertEqual(response_event["run"]["status"], "completed")
            self.assertEqual(
                [card["type"] for card in response_event["included"]["result_cards"]],
                ["operation_result"],
            )
            with self.SessionLocal() as db:
                run = db.get(AIAgentRun, initial["run"]["id"])
                message = db.scalar(
                    select(AIMessage).where(
                        AIMessage.run_id == initial["run"]["id"],
                        AIMessage.role == "assistant",
                    )
                )
                assert run is not None and message is not None
                self.assertEqual(run.status, "completed")
                self.assertIsNone(run.error)
                self.assertEqual(message.status, "completed")
                self.assertNotIn("AI 工作台暂时无法完成这次请求", message.content)

        def test_ai_workspace_worker_exception_after_approval_keeps_success_card(self) -> None:
            provider = ProviderExceptionAfterApprovalProvider()
            with patch_ai_workspace_provider(provider):
                response = self.client.post(
                    "/api/ai/chat",
                    json={"message": "新增审批后异常测试食物"},
                )
                self.assertEqual(response.status_code, 200, response.text)
                initial = response.json()
                approval = initial["included"]["approvals"][0]
                with self.SessionLocal() as db:
                    draft = db.get(AITaskDraft, approval["draft_id"])
                    self.assertIsNotNone(draft)
                    assert draft is not None
                    draft.ai_metadata = {
                        "continuation": {
                            "version": 1,
                            "workflowId": "wf-food-exception-followup",
                            "stepKey": "food-approved",
                            "reasonCode": "post_approval_followup",
                            "nextSkillKey": "food_profile",
                            "resumeSkillKey": "food_profile",
                            "stateSchema": "food_followup.v1",
                            "state": {"goal": "确认后继续处理，随后给出简短总结。"},
                        },
                    }
                    db.commit()
                with self.client.stream(
                    "POST",
                    f"/api/ai/conversations/{initial['conversation_id']}/approvals/{approval['id']}/decision/stream",
                    json={
                        "decision": "approved",
                        "draft_version": approval["draft_version"],
                        "values": approval["initial_values"],
                    },
                ) as stream_response:
                    self.assertEqual(stream_response.status_code, 200)
                    body = "".join(stream_response.iter_text())

            self.assertEqual(provider.calls, 2)
            self.assertNotIn("AI 服务暂时不可用，请稍后重试。", body)
            response_event = _response_event(body)
            self.assertEqual(response_event["run"]["status"], "completed")
            self.assertEqual(
                [card["type"] for card in response_event["included"]["result_cards"]],
                ["operation_result"],
            )

        def test_ai_workspace_cancel_running_run_stays_busy_until_worker_finalizes(self) -> None:
            with self.SessionLocal() as db:
                conversation = AIConversation(
                    id="conversation-cancel",
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                    visibility=AIConversationVisibility.PRIVATE,
                    prompt="安排三天晚餐",
                    response="",
                    context={"activeRunId": "agent-run-cancel", "workspace": True},
                    last_run_status="running",
                    created_by=self.user.id,
                )
                run = AIAgentRun(
                    id="agent-run-cancel",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    message_id=None,
                    agent_key="workspace_orchestrator",
                    feature_key="ai_workspace_chat",
                    intent="meal_plan",
                    input_summary="安排三天晚餐",
                    context_summary={},
                    output_summary="",
                    status="running",
                    model="rules",
                    input={"prompt": "安排三天晚餐", "subject": {}},
                    output={},
                    tool_calls=[],
                    duration_ms=0,
                    created_by=self.user.id,
                )
                db.add_all([conversation, run])
                db.commit()
            response = self.client.post("/api/ai/runs/agent-run-cancel/cancel")
            self.assertEqual(response.status_code, 202, response.text)
            data = response.json()
            self.assertEqual(data["outcome"], "cancel_requested")
            self.assertEqual(data["request"]["status"], "requested")
            self.assertEqual(data["run"]["status"], "cancelling")
            self.assertEqual(data["events"], [])
            with self.SessionLocal() as db:
                conversation = db.get(AIConversation, "conversation-cancel")
                self.assertIsNotNone(conversation)
                assert conversation is not None
                self.assertEqual(conversation.last_run_status, "running")
                self.assertEqual((conversation.context or {}).get("activeRunId"), "agent-run-cancel")

        def test_approval_followup_empty_response_appends_fallback_and_clears_active_run(self) -> None:
            with self.SessionLocal() as db:
                conversation = AIConversation(
                    id="conversation-empty-followup",
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                    visibility=AIConversationVisibility.PRIVATE,
                    prompt="确认更新菜谱",
                    response="",
                    context={"activeRunId": "agent_run-empty-followup", "workspace": True},
                    last_run_status="running",
                    created_by=self.user.id,
                )
                run = AIAgentRun(
                    id="agent_run-empty-followup",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    message_id=None,
                    agent_key="workspace_orchestrator",
                    feature_key="ai_workspace_chat",
                    intent="recipe_draft",
                    input_summary="确认更新菜谱",
                    context_summary={},
                    output_summary="",
                    status="running",
                    model="rules",
                    input={"prompt": "确认更新菜谱", "subject": {}},
                    output={},
                    tool_calls=[],
                    duration_ms=0,
                    created_by=self.user.id,
                )
                message = AIMessage(
                    id="message-empty-followup",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    content_type="parts",
                    parts=[
                        {
                            "id": "result-empty-followup",
                            "type": "result_card",
                            "card": {
                                "id": "operation-result-empty-followup",
                                "type": "operation_result",
                                "title": "已更新菜谱",
                                "data": {"approvalId": "approval-empty-followup"},
                            },
                        }
                    ],
                    run_id=run.id,
                    status="running",
                    message_metadata={},
                    created_by=self.user.id,
                )
                db.add_all([conversation, run, message])
                db.commit()

                provider = EmptyApprovalFollowupProvider()
                runner = WorkspaceHarnessRunner(AIApplicationService(db, provider=provider))
                state = {
                    "family_id": self.family.id,
                    "user_id": self.user.id,
                    "conversation_id": conversation.id,
                    "run_id": run.id,
                    "assistant_message_id": message.id,
                    "message": "确认更新菜谱",
                    "status": "running",
                    "error": None,
                }
                decision_result = {
                    "approval": {
                        "id": "approval-empty-followup",
                        "message_id": message.id,
                        "decision": "approved",
                    },
                    "operation": {
                        "status": "completed",
                        "action_summary": "已更新菜谱。",
                    },
                }
                runner.approval_followup_streamer.stream_followup(
                    state,
                    decision_result,
                    terminal_status="completed",
                )
                runner.approval_followup_streamer.stream_followup(
                    state,
                    decision_result,
                    terminal_status="completed",
                )
                db.commit()
                self.assertEqual(provider.calls, 1)
                self.assertIsNotNone(provider.usage_attribution)
                self.assertEqual(provider.usage_attribution.family_id, self.family.id)
                self.assertEqual(provider.usage_attribution.actor_user_id, self.user.id)
                self.assertEqual(
                    provider.usage_attribution.logical_operation_id,
                    f"{run.id}:approval-followup:approval-empty-followup",
                )

            with self.SessionLocal() as db:
                message = db.get(AIMessage, "message-empty-followup")
                self.assertIsNotNone(message)
                assert message is not None
                self.assertIn("已更新菜谱。", message.content)
                self.assertIn("你可以继续告诉我需要调整的内容。", message.content)
                completion_parts = [
                    part
                    for part in message.parts
                    if part.get("id") == "approval-summary:approval-empty-followup"
                ]
                self.assertEqual(len(completion_parts), 1)
                self.assertEqual(message.status, "completed")
                self.assertNotIn("liveStreaming", message.message_metadata or {})
                conversation = db.get(AIConversation, "conversation-empty-followup")
                self.assertIsNotNone(conversation)
                assert conversation is not None
                self.assertEqual(conversation.last_run_status, "completed")
                self.assertNotIn("activeRunId", conversation.context or {})

        def test_finalize_terminal_run_persists_fallback_text_and_terminal_event(self) -> None:
            from app.ai.harness.workspace_runner import WorkspaceHarnessRunner

            with self.SessionLocal() as db:
                conversation = AIConversation(
                    id="conversation-finalize-stale-active",
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                    visibility=AIConversationVisibility.PRIVATE,
                    prompt="确认更新菜谱",
                    response="",
                    context={"activeRunId": "agent_run-finalize-stale-active", "workspace": True},
                    last_run_status="running",
                    created_by=self.user.id,
                )
                run = AIAgentRun(
                    id="agent_run-finalize-stale-active",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    message_id=None,
                    agent_key="workspace_orchestrator",
                    feature_key="ai_workspace_chat",
                    intent="recipe_draft",
                    input_summary="确认更新菜谱",
                    context_summary={},
                    output_summary="",
                    status="running",
                    model="rules",
                    input={"prompt": "确认更新菜谱", "subject": {}},
                    output={},
                    tool_calls=[],
                    duration_ms=0,
                    created_by=self.user.id,
                )
                message = AIMessage(
                    id="message-finalize-stale-active",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    content_type="parts",
                    parts=[
                        {
                            "id": "result-finalize-stale-active",
                            "type": "result_card",
                            "card": {"id": "operation-result-finalize-stale-active", "type": "operation_result", "title": "已更新菜谱"},
                        }
                    ],
                    run_id=run.id,
                    status="running",
                    message_metadata={"liveStreaming": True, "livePartIds": ["result-finalize-stale-active"]},
                    created_by=self.user.id,
                )
                db.add_all([conversation, run, message])
                db.flush()

                WorkspaceHarnessRunner(AIApplicationService(db, provider=FakeChatProvider()))._finalize(
                    {
                        "family_id": self.family.id,
                        "user_id": self.user.id,
                        "conversation_id": conversation.id,
                        "run_id": run.id,
                        "assistant_message_id": message.id,
                        "message": "确认更新菜谱",
                        "status": "completed",
                        "error": None,
                    }
                )

                self.assertEqual(run.status, "completed")
                self.assertEqual(conversation.last_run_status, "completed")
                self.assertEqual(conversation.response, "任务已完成。")
                self.assertNotIn("activeRunId", conversation.context or {})
                self.assertEqual(message.content, "任务已完成。")
                self.assertEqual(message.status, "completed")
                self.assertNotIn("liveStreaming", message.message_metadata or {})
                events = list(
                    db.scalars(
                        select(AIConversationEvent)
                        .where(AIConversationEvent.conversation_id == conversation.id)
                        .order_by(AIConversationEvent.sequence.asc())
                    )
                )
                self.assertEqual([event.event_type for event in events], ["part.appended", "run.terminal"])
                self.assertEqual(message.snapshot_sequence, events[-1].sequence)

        def test_ai_workspace_finalize_does_not_overwrite_cancelled_run(self) -> None:
            from app.ai.harness.workspace_runner import WorkspaceHarnessRunner

            with self.SessionLocal() as db:
                conversation = AIConversation(
                    id="conversation-cancel-finalize",
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                    visibility=AIConversationVisibility.PRIVATE,
                    prompt="安排三天晚餐",
                    response="",
                    context={"workspace": True},
                    last_run_status="cancelled",
                    created_by=self.user.id,
                )
                run = AIAgentRun(
                    id="agent_run-cancel-finalize",
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    message_id=None,
                    agent_key="workspace_orchestrator",
                    feature_key="ai_workspace_chat",
                    intent="meal_plan",
                    input_summary="安排三天晚餐",
                    context_summary={},
                    output_summary="",
                    status="cancelled",
                    model="fake-model",
                    input={"prompt": "安排三天晚餐", "subject": {}},
                    output={},
                    tool_calls=[],
                    duration_ms=0,
                    created_by=self.user.id,
                )
                db.add_all([conversation, run])
                db.flush()
                message = AITimelineService(db).create_message(
                    family_id=self.family.id,
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    content_type="parts",
                    parts=[],
                    run_id=run.id,
                    status="running",
                    created_by=self.user.id,
                ).message
                assert message is not None

                WorkspaceHarnessRunner(AIApplicationService(db, provider=FakeChatProvider()))._finalize(
                    {
                        "family_id": self.family.id,
                        "user_id": self.user.id,
                        "conversation_id": conversation.id,
                        "run_id": run.id,
                        "assistant_message_id": message.id,
                        "message": "安排三天晚餐",
                        "status": "completed",
                        "error": None,
                    }
                )

                self.assertEqual(run.status, "cancelled")
                self.assertEqual(conversation.last_run_status, "cancelled")

        def test_ai_workspace_phase4_retries_failed_run_in_same_conversation(self) -> None:
            failed_response = self.client.post("/api/ai/chat", json={"message": "随便聊聊"})
            self.assertEqual(failed_response.status_code, 200, failed_response.text)
            data = failed_response.json()
            with self.SessionLocal() as db:
                run = db.get(AIAgentRun, data["run"]["id"])
                assert run is not None
                run.status = "failed"
                run.error = "forced failure"
                db.commit()
            retry_response = self.client.post(f"/api/ai/runs/{data['run']['id']}/retry")
            self.assertEqual(retry_response.status_code, 200, retry_response.text)
            retry_data = retry_response.json()
            self.assertEqual(retry_data["conversation_id"], data["conversation_id"])
            self.assertNotEqual(retry_data["run"]["id"], data["run"]["id"])

        def test_generation_entrypoint_retry_propagates_capability(self) -> None:
            from app.services.ai_contracts.draft_contracts import AI_DRAFT_CONTRACTS_HEADER
            from app.ai.tools.base import ToolContext

            failed_response = self.client.post("/api/ai/chat", json={"message": "随便聊聊"})
            self.assertEqual(failed_response.status_code, 200, failed_response.text)
            data = failed_response.json()
            with self.SessionLocal() as db:
                run = db.get(AIAgentRun, data["run"]["id"])
                assert run is not None
                run.status = "failed"
                run.error = "forced failure"
                db.commit()

            captured: list[frozenset[str]] = []
            original_init = ToolContext.__init__

            def spy_init(self, *args, **kwargs):
                captured.append(frozenset(kwargs.get("generation_contracts") or ()))
                return original_init(self, *args, **kwargs)

            with patch.object(ToolContext, "__init__", spy_init):
                retry_response = self.client.post(
                    f"/api/ai/runs/{data['run']['id']}/retry",
                    headers={AI_DRAFT_CONTRACTS_HEADER: "recipe_cook_operation.v2"},
                )
            self.assertEqual(retry_response.status_code, 200, retry_response.text)
            self.assertIn(
                frozenset({"recipe_cook_operation.v2"}),
                captured,
            )
            self.assertEqual(retry_response.headers.get("Cache-Control"), "private, no-store")
            self.assertIn(
                AI_DRAFT_CONTRACTS_HEADER.lower(),
                {field.strip().lower() for field in retry_response.headers.get("Vary", "").split(",")},
            )

        def test_generation_entrypoint_chat_stream_propagates_capability(self) -> None:
            from app.services.ai_contracts.draft_contracts import AI_DRAFT_CONTRACTS_HEADER
            from app.ai.tools.base import ToolContext

            captured: list[frozenset[str]] = []
            original_init = ToolContext.__init__

            def spy_init(self, *args, **kwargs):
                captured.append(frozenset(kwargs.get("generation_contracts") or ()))
                return original_init(self, *args, **kwargs)

            with patch.object(ToolContext, "__init__", spy_init):
                with self.client.stream(
                    "POST",
                    "/api/ai/chat/stream",
                    json={"message": "库存怎么样"},
                    headers={AI_DRAFT_CONTRACTS_HEADER: "recipe_cook_operation.v2"},
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    body = "".join(response.iter_text())
                    vary = response.headers.get("Vary")
            self.assertIn("event: response", body)
            self.assertIn(
                frozenset({"recipe_cook_operation.v2"}),
                captured,
            )
            self.assertIn(
                AI_DRAFT_CONTRACTS_HEADER.lower(),
                {field.strip().lower() for field in (vary or "").split(",")},
            )

        def test_ai_workspace_phase4_regenerates_message_part_with_same_context(self) -> None:
            response = self.client.post("/api/ai/chat", json={"message": "今日吃什么？", "quick_task": "today_recommendation"})
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            result_part = next(part for part in data["message"]["parts"] if part["type"] == "result_card")
            regenerate_response = self.client.post(
                f"/api/ai/messages/{data['message']['id']}/parts/{result_part['id']}/regenerate"
            )
            self.assertEqual(regenerate_response.status_code, 200, regenerate_response.text)
            regenerated = regenerate_response.json()
            self.assertEqual(regenerated["conversation_id"], data["conversation_id"])
            self.assertEqual(regenerated["run"]["agent_key"], data["run"]["agent_key"])

        def test_generation_entrypoint_regenerate_propagates_capability(self) -> None:
            from app.services.ai_contracts.draft_contracts import AI_DRAFT_CONTRACTS_HEADER
            from app.ai.tools.base import ToolContext

            response = self.client.post(
                "/api/ai/chat",
                json={"message": "今日吃什么？", "quick_task": "today_recommendation"},
            )
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            result_part = next(part for part in data["message"]["parts"] if part["type"] == "result_card")

            captured: list[frozenset[str]] = []
            original_init = ToolContext.__init__

            def spy_init(self, *args, **kwargs):
                captured.append(frozenset(kwargs.get("generation_contracts") or ()))
                return original_init(self, *args, **kwargs)

            with patch.object(ToolContext, "__init__", spy_init):
                regenerate_response = self.client.post(
                    f"/api/ai/messages/{data['message']['id']}/parts/{result_part['id']}/regenerate",
                    headers={AI_DRAFT_CONTRACTS_HEADER: "recipe_cook_operation.v2"},
                )
            self.assertEqual(regenerate_response.status_code, 200, regenerate_response.text)
            self.assertIn(
                frozenset({"recipe_cook_operation.v2"}),
                captured,
            )

        def test_stream_retry_failed_and_cancelled_runs_emits_timeline_and_response(self) -> None:
            from app.services.ai_contracts.draft_contracts import AI_DRAFT_CONTRACTS_HEADER
            from app.ai.tools.base import ToolContext

            initial = self.client.post("/api/ai/chat", json={"message": "随便聊聊"})
            self.assertEqual(initial.status_code, 200, initial.text)
            data = initial.json()
            with self.SessionLocal() as db:
                run = db.get(AIAgentRun, data["run"]["id"])
                assert run is not None
                run.status = "failed"
                run.error = "forced failure"
                db.commit()

            captured: list[frozenset[str]] = []
            original_init = ToolContext.__init__

            def spy_init(self, *args, **kwargs):
                captured.append(frozenset(kwargs.get("generation_contracts") or ()))
                return original_init(self, *args, **kwargs)

            with patch.object(ToolContext, "__init__", spy_init):
                with self.client.stream(
                    "POST",
                    f"/api/ai/runs/{data['run']['id']}/retry/stream",
                    json={"client_run_id": "agent_run-stream-retry-1"},
                    headers={AI_DRAFT_CONTRACTS_HEADER: "recipe_cook_operation.v2"},
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    body = "".join(response.iter_text())
                    vary = response.headers.get("Vary")
                    cache_control = response.headers.get("Cache-Control")

            self.assertIn("event: timeline", body)
            self.assertIn("event: response", body)
            self.assertIn('"agent_run-stream-retry-1"', body)
            self.assertEqual(cache_control, "no-cache, no-transform")
            self.assertIn(
                AI_DRAFT_CONTRACTS_HEADER.lower(),
                {field.strip().lower() for field in (vary or "").split(",")},
            )
            self.assertIn(
                frozenset({"recipe_cook_operation.v2"}),
                captured,
            )

            # Cancelled run is also retryable over SSE without request body
            with self.SessionLocal() as db:
                cancelled_run = db.get(AIAgentRun, "agent_run-stream-retry-1")
                assert cancelled_run is not None
                cancelled_run.status = "cancelled"
                db.commit()

            with self.client.stream(
                "POST",
                "/api/ai/runs/agent_run-stream-retry-1/retry/stream",
            ) as cancel_retry_response:
                self.assertEqual(cancel_retry_response.status_code, 200)
                cancel_retry_body = "".join(cancel_retry_response.iter_text())
            self.assertIn("event: timeline", cancel_retry_body)
            self.assertIn("event: response", cancel_retry_body)

        def test_stream_retry_rejects_non_retryable_status_with_409(self) -> None:
            initial = self.client.post("/api/ai/chat", json={"message": "随便聊聊"})
            self.assertEqual(initial.status_code, 200, initial.text)
            run_id = initial.json()["run"]["id"]

            response = self.client.post(f"/api/ai/runs/{run_id}/retry/stream")
            self.assertEqual(response.status_code, 409, response.text)

        def test_stream_retry_replays_persisted_draft_result_without_reinvoking_chat(self) -> None:
            from app.ai.workflows.run_lifecycle import DraftRetryResolution

            initial = self.client.post("/api/ai/chat", json={"message": "随便聊聊"})
            self.assertEqual(initial.status_code, 200, initial.text)
            data = initial.json()

            resolution = DraftRetryResolution(
                conversation_id=data["conversation_id"],
                run_id=data["run"]["id"],
                kind="persisted_result_replay",
            )
            with patch(
                "app.ai.workspace_service.recover_or_replay_draft_run",
                return_value=resolution,
            ), patch(
                "app.ai.workspace_service.AIApplicationService.stream_chat",
                side_effect=AssertionError("draft replay must not re-run stream_chat"),
            ):
                with self.client.stream(
                    "POST",
                    f"/api/ai/runs/{data['run']['id']}/retry/stream",
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    body = "".join(response.iter_text())

            self.assertIn("event: response", body)
            self.assertIn(data["run"]["id"], body)

        def test_stream_retry_surfaces_409_error_frame_when_conversation_has_active_run(self) -> None:
            from app.services.ai_contracts.errors import AIConflictError

            initial = self.client.post("/api/ai/chat", json={"message": "随便聊聊"})
            self.assertEqual(initial.status_code, 200, initial.text)
            data = initial.json()
            with self.SessionLocal() as db:
                run = db.get(AIAgentRun, data["run"]["id"])
                assert run is not None
                run.status = "failed"
                db.commit()

            with patch(
                "app.ai.workspace_service.AIApplicationService.stream_chat",
                side_effect=AIConflictError("当前会话已有进行中的任务"),
            ):
                with self.client.stream(
                    "POST",
                    f"/api/ai/runs/{data['run']['id']}/retry/stream",
                ) as response:
                    self.assertEqual(response.status_code, 200)
                    body = "".join(response.iter_text())

            self.assertIn("event: error", body)
            self.assertIn('"status": 409', body)
            self.assertIn("当前会话已有进行中的任务", body)
