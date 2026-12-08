from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services.ai_contracts.errors import ApprovalRequired
from app.ai.workflows.orchestrator.draft_capture import (
    capture_draft_output,
    enforce_single_draft_per_call,
)
from app.ai.workflows.orchestrator.state import OrchestratorRunState
from app.services.ai_auto_execution.intent_evidence import _number_value, _quantity_value


def test_chinese_number_value_handles_ban_without_key_error() -> None:
    assert _number_value("半") == Decimal("0.5")
    assert _number_value("一半") == Decimal("0.5")
    assert _number_value("两半") == Decimal("2.5")
    assert _number_value("半半") is None
    assert _quantity_value("买一半盒牛奶") == Decimal("0.5")
    assert _quantity_value("买两盒牛奶") == Decimal("2")


def test_second_draft_after_auto_execution_degrades_to_manual_approval_without_empty_draft_crash() -> None:
    class StubInjectionManager:
        skill_registry = None

        def draft_type_from_tool_output(self, tool_name: str, draft: dict, active: list[str]) -> str:
            del active
            return "food_profile" if tool_name == "food.create_draft" else "shopping_list"

        def skill_keys_for_tool(self, tool_name: str, active: list[str]) -> list[str]:
            del tool_name, active
            return []

    state = SimpleNamespace(
        active_skill_keys=["food_profile", "shopping_list"],
        draft_created_this_call=False,
        draft_routed_this_call=False,
        draft_input_keys_this_call=set(),
        published_drafts_by_key={},
        draft_outputs=[],
    )
    manager = StubInjectionManager()

    # Draft 1 auto-executes and returns an operation_result tool payload.
    auto_outcome = SimpleNamespace(
        draft_id="draft-1",
        approval_id=None,
        operation_id="op-1",
        projection=None,
    )
    first_result = capture_draft_output(
        state=state,
        injection_manager=manager,
        tool_name="food.create_draft",
        tool_payload={"draft": {"action": "set_favorite"}},
        output={"draft": {"action": "set_favorite", "targetId": "food-1"}},
        continuation={},
        progressive_draft_publisher=lambda _record: {
            "draft_id": "draft-1",
            "route_status": "auto_executed",
            "route_outcome": auto_outcome,
        },
    )
    assert first_result is not None
    assert first_result["operation_result"]["route_status"] == "auto_executed"
    assert state.draft_routed_this_call is True
    assert state.draft_created_this_call is False

    # Draft 2 in the same turn must NOT be pre-blocked by enforce_single_draft_per_call;
    # instead it runs through capture_draft_output and cleanly pauses for manual approval.
    enforce_single_draft_per_call(
        state=state,
        injection_manager=manager,
        tool_name="shopping.create_draft",
        tool_payload={"draft": {"action": "create"}},
    )
    with pytest.raises(ApprovalRequired):
        capture_draft_output(
            state=state,
            injection_manager=manager,
            tool_name="shopping.create_draft",
            tool_payload={"draft": {"action": "create"}},
            output={"draft": {"action": "create", "items": []}},
            continuation={},
            progressive_draft_publisher=lambda _record: {
                "draft_id": "draft-2",
                "approval_id": "approval-2",
                "route_status": "manual_confirmation",
            },
        )
    assert state.draft_created_this_call is True
    pending = [d for d in state.draft_outputs if d.get("route_status") == "manual_confirmation"]
    assert len(pending) == 1
    assert pending[0]["approval_id"] == "approval-2"
