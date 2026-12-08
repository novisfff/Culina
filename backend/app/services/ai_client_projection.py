from __future__ import annotations

import copy
from typing import Any

from app.services.ai_contracts.draft_contracts import (
    CHANGESET_BUNDLE_V1,
    RECIPE_COOK_V1,
    RECIPE_COOK_V2,
    ClientContractUpgradeRequired,
    DraftContractCapabilities,
)

UPGRADE_TEXT = "当前应用版本不支持新的做菜确认，请刷新并更新后继续。原草稿仍会安全保留。"
CHANGESET_UPGRADE_TEXT = "当前应用版本不支持组合方案单确认，请刷新并更新后继续。原方案单仍会安全保留。"
PUBLIC_CONVERSATION_CONTEXT_KEYS = frozenset({"activeRunId", "thinking_tier"})

_GATED_RECIPE_COOK_VERSIONS = frozenset({RECIPE_COOK_V1, RECIPE_COOK_V2})
_GATED_CONTRACT_VERSIONS = frozenset({RECIPE_COOK_V1, RECIPE_COOK_V2, CHANGESET_BUNDLE_V1})


def approval_contract_schema(approval: Any) -> str | None:
    if isinstance(approval, dict):
        return _schema_from_approval(approval)
    if getattr(approval, "changeset_id", None):
        return CHANGESET_BUNDLE_V1
    schema = str(getattr(approval, "draft_schema_version", None) or "").strip()
    return schema or None


def require_viewer_contract(schema_version: str | None, capabilities: DraftContractCapabilities) -> None:
    schema = str(schema_version or "").strip()
    if not schema or schema == RECIPE_COOK_V1:
        return
    if schema == CHANGESET_BUNDLE_V1 and not capabilities.supports_changeset_bundle_v1:
        raise ClientContractUpgradeRequired(CHANGESET_UPGRADE_TEXT)
    if schema == RECIPE_COOK_V2 and RECIPE_COOK_V2 not in capabilities.recipe_cook_versions:
        raise ClientContractUpgradeRequired()
    if schema in _GATED_RECIPE_COOK_VERSIONS and schema not in capabilities.recipe_cook_versions:
        raise ClientContractUpgradeRequired()


def viewer_supports_schema(schema_version: str | None, capabilities: DraftContractCapabilities) -> bool:
    try:
        require_viewer_contract(schema_version, capabilities)
    except ClientContractUpgradeRequired:
        return False
    return True


def extract_contract_schema(value: Any) -> str | None:
    """Return the first gated draft-contract schema version found in a payload tree."""
    found = _collect_contract_schemas(value, limit=1)
    return next(iter(found), None)


def artifact_contains_v2_command(artifact: Any) -> bool:
    return RECIPE_COOK_V2 in _collect_contract_schemas(artifact)


def project_ai_conversation(payload: dict[str, Any], capabilities: DraftContractCapabilities) -> dict[str, Any]:
    del capabilities  # public allowlist is viewer-independent
    projected = {
        key: copy.deepcopy(value)
        for key, value in payload.items()
        if key != "context"
    }
    source = payload.get("context") if isinstance(payload.get("context"), dict) else {}
    projected["context"] = {
        key: copy.deepcopy(source[key])
        for key in PUBLIC_CONVERSATION_CONTEXT_KEYS
        if key in source
    }
    return projected


def upgrade_message_part(part_id: str, *, schema: str | None = None) -> dict[str, Any]:
    text = CHANGESET_UPGRADE_TEXT if schema == CHANGESET_BUNDLE_V1 else UPGRADE_TEXT
    return {
        "id": part_id,
        "type": "error_recovery",
        "status": "blocked",
        "text": text,
    }


def _project_message_part_inplace(part: dict[str, Any], capabilities: DraftContractCapabilities) -> dict[str, Any]:
    if not isinstance(part, dict):
        return part
    part_type = str(part.get("type") or "")
    if part_type == "draft":
        draft = part.get("draft") if isinstance(part.get("draft"), dict) else {}
        schema = _schema_from_draft(draft)
        if not viewer_supports_schema(schema, capabilities):
            return upgrade_message_part(str(part.get("id") or "draft-part"), schema=schema)
        part["draft"] = _project_ai_draft_inplace(draft, capabilities)
        return part
    if part_type == "approval_request":
        approval = part.get("approval") if isinstance(part.get("approval"), dict) else {}
        schema = _schema_from_approval(approval)
        if not viewer_supports_schema(schema, capabilities):
            return upgrade_message_part(str(part.get("id") or "approval-part"), schema=schema)
        part["approval"] = _project_ai_approval_inplace(approval, capabilities)
        return part
    if part_type == "result_card" and isinstance(part.get("card"), dict):
        card = part["card"]
        if RECIPE_COOK_V2 in _collect_contract_schemas(card) and not viewer_supports_schema(
            RECIPE_COOK_V2, capabilities
        ):
            return upgrade_message_part(str(part.get("id") or "card-part"))
        part["card"] = _project_result_card_for_viewer(card, capabilities, copy_on_mutate=False)
    return part


def project_message_part(part: dict[str, Any], capabilities: DraftContractCapabilities) -> dict[str, Any]:
    return _project_message_part_inplace(copy.deepcopy(part), capabilities)


def _project_message_metadata_inplace(
    metadata: dict[str, Any],
    capabilities: DraftContractCapabilities,
) -> dict[str, Any]:
    if not isinstance(metadata, dict):
        return {}
    artifacts = metadata.get("artifacts")
    if not isinstance(artifacts, list):
        return metadata
    if viewer_supports_schema(RECIPE_COOK_V2, capabilities):
        metadata["artifacts"] = [item for item in artifacts if isinstance(item, dict)]
        return metadata
    metadata["artifacts"] = [
        item
        for item in artifacts
        if isinstance(item, dict) and not artifact_contains_v2_command(item)
    ]
    return metadata


def project_message_metadata(metadata: dict[str, Any], capabilities: DraftContractCapabilities) -> dict[str, Any]:
    projected = copy.deepcopy(metadata) if isinstance(metadata, dict) else {}
    return _project_message_metadata_inplace(projected, capabilities)


def _project_ai_message_inplace(payload: dict[str, Any], capabilities: DraftContractCapabilities) -> dict[str, Any]:
    payload["parts"] = [
        _project_message_part_inplace(part, capabilities)
        for part in payload.get("parts") or []
        if isinstance(part, dict)
    ]
    payload["metadata"] = _project_message_metadata_inplace(payload.get("metadata") or {}, capabilities)
    return payload


def project_ai_message(payload: dict[str, Any], capabilities: DraftContractCapabilities) -> dict[str, Any]:
    return _project_ai_message_inplace(copy.deepcopy(payload), capabilities)


def _project_ai_timeline_event_inplace(
    payload: dict[str, Any],
    capabilities: DraftContractCapabilities,
) -> dict[str, Any]:
    event_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    if isinstance(event_payload.get("message"), dict):
        event_payload["message"] = _project_ai_message_inplace(event_payload["message"], capabilities)
    if isinstance(event_payload.get("part"), dict):
        event_payload["part"] = _project_message_part_inplace(event_payload["part"], capabilities)
    payload["payload"] = event_payload
    return payload


def project_ai_timeline_event(payload: dict[str, Any], capabilities: DraftContractCapabilities) -> dict[str, Any]:
    """Project the public payload carried by a canonical timeline event.

    Timeline identity and sequence are never altered by viewer capability
    projection; only nested message/part/card data is filtered using the same
    contract rules as snapshots and legacy response envelopes.
    """
    return _project_ai_timeline_event_inplace(copy.deepcopy(payload), capabilities)


def _project_ai_draft_inplace(payload: dict[str, Any], capabilities: DraftContractCapabilities) -> dict[str, Any]:
    schema = _schema_from_draft(payload)
    if viewer_supports_schema(schema, capabilities):
        return payload
    # Defense in depth: never hand an editable gated command to an old viewer.
    payload["payload"] = {}
    return payload


def project_ai_draft(payload: dict[str, Any], capabilities: DraftContractCapabilities) -> dict[str, Any]:
    return _project_ai_draft_inplace(copy.deepcopy(payload), capabilities)


def _project_ai_approval_inplace(payload: dict[str, Any], capabilities: DraftContractCapabilities) -> dict[str, Any]:
    schema = _schema_from_approval(payload)
    if viewer_supports_schema(schema, capabilities):
        return payload
    payload["initial_values"] = {}
    payload["submitted_values"] = {}
    payload["field_schema"] = []
    return payload


def project_ai_approval(payload: dict[str, Any], capabilities: DraftContractCapabilities) -> dict[str, Any]:
    return _project_ai_approval_inplace(copy.deepcopy(payload), capabilities)


def _project_ai_chat_response_inplace(
    payload: dict[str, Any],
    capabilities: DraftContractCapabilities,
) -> dict[str, Any]:
    if isinstance(payload.get("message"), dict):
        payload["message"] = _project_ai_message_inplace(payload["message"], capabilities)
    next_included = payload.get("included") if isinstance(payload.get("included"), dict) else {}
    drafts = next_included.get("drafts") if isinstance(next_included.get("drafts"), list) else []
    approvals = next_included.get("approvals") if isinstance(next_included.get("approvals"), list) else []
    next_included["drafts"] = [
        _project_ai_draft_inplace(item, capabilities)
        for item in drafts
        if isinstance(item, dict) and viewer_supports_schema(_schema_from_draft(item), capabilities)
    ]
    next_included["approvals"] = [
        _project_ai_approval_inplace(item, capabilities)
        for item in approvals
        if isinstance(item, dict) and viewer_supports_schema(_schema_from_approval(item), capabilities)
    ]
    if "result_cards" in next_included and isinstance(next_included.get("result_cards"), list):
        next_included["result_cards"] = [
            _project_result_card_for_viewer(card, capabilities, copy_on_mutate=False)
            for card in next_included["result_cards"]
            if isinstance(card, dict)
            and (
                viewer_supports_schema(RECIPE_COOK_V2, capabilities)
                or RECIPE_COOK_V2 not in _collect_contract_schemas(card)
            )
        ]
    payload["included"] = next_included
    if isinstance(payload.get("events"), list):
        payload["events"] = [
            _project_ai_run_event_inplace(event, capabilities) if isinstance(event, dict) else event
            for event in payload["events"]
        ]
    if isinstance(payload.get("timeline_events"), list):
        payload["timeline_events"] = [
            _project_ai_timeline_event_inplace(event, capabilities) if isinstance(event, dict) else event
            for event in payload["timeline_events"]
        ]
    return payload


def project_ai_chat_response(payload: dict[str, Any], capabilities: DraftContractCapabilities) -> dict[str, Any]:
    return _project_ai_chat_response_inplace(copy.deepcopy(payload), capabilities)


def _project_ai_decision_response_inplace(
    payload: dict[str, Any],
    capabilities: DraftContractCapabilities,
) -> dict[str, Any]:
    if isinstance(payload.get("approval"), dict):
        payload["approval"] = _project_ai_approval_inplace(payload["approval"], capabilities)
    if isinstance(payload.get("draft"), dict):
        payload["draft"] = _project_ai_draft_inplace(payload["draft"], capabilities)
    if isinstance(payload.get("changeset"), dict) and not capabilities.supports_changeset_bundle_v1:
        payload["changeset"] = None
    if isinstance(payload.get("message"), dict):
        payload["message"] = _project_ai_message_inplace(payload["message"], capabilities)
    if isinstance(payload.get("business_entity"), dict):
        # Do not gate on first-schema only: composite trees can surface v1 before nested v2.
        if (
            not viewer_supports_schema(RECIPE_COOK_V2, capabilities)
            and RECIPE_COOK_V2 in _collect_contract_schemas(payload["business_entity"])
        ):
            payload["business_entity"] = _strip_v2_commands(payload["business_entity"])
    return payload


def project_ai_decision_response(payload: dict[str, Any], capabilities: DraftContractCapabilities) -> dict[str, Any]:
    return _project_ai_decision_response_inplace(copy.deepcopy(payload), capabilities)


def _project_ai_run_event_inplace(
    payload: dict[str, Any],
    capabilities: DraftContractCapabilities,
) -> dict[str, Any]:
    if isinstance(payload.get("message"), dict):
        payload["message"] = _project_ai_message_inplace(payload["message"], capabilities)
    if isinstance(payload.get("part"), dict):
        payload["part"] = _project_message_part_inplace(payload["part"], capabilities)
    if isinstance(payload.get("approval"), dict):
        schema = _schema_from_approval(payload["approval"])
        if viewer_supports_schema(schema, capabilities):
            payload["approval"] = _project_ai_approval_inplace(payload["approval"], capabilities)
        else:
            payload.pop("approval", None)
    if isinstance(payload.get("draft"), dict):
        schema = _schema_from_draft(payload["draft"])
        if viewer_supports_schema(schema, capabilities):
            payload["draft"] = _project_ai_draft_inplace(payload["draft"], capabilities)
        else:
            payload.pop("draft", None)
    if isinstance(payload.get("payload"), dict):
        # Always scan the full tree for nested v2; first-schema short-circuit can miss it.
        if (
            not viewer_supports_schema(RECIPE_COOK_V2, capabilities)
            and RECIPE_COOK_V2 in _collect_contract_schemas(payload["payload"])
        ):
            payload["payload"] = _strip_v2_commands(payload["payload"])
    return payload


def project_ai_run_event(payload: dict[str, Any], capabilities: DraftContractCapabilities) -> dict[str, Any]:
    return _project_ai_run_event_inplace(copy.deepcopy(payload), capabilities)


def project_ai_sse_event(
    event_name: str,
    data: dict[str, Any],
    *,
    viewer_capabilities: DraftContractCapabilities,
) -> tuple[str, dict[str, Any]]:
    name = str(event_name or "")
    projected = copy.deepcopy(data) if isinstance(data, dict) else {}
    if name == "response":
        return name, _project_ai_chat_response_inplace(projected, viewer_capabilities)
    if name == "timeline":
        return name, _project_ai_timeline_event_inplace(projected, viewer_capabilities)
    if isinstance(projected.get("timeline_event"), dict):
        projected["timeline_event"] = _project_ai_timeline_event_inplace(
            projected["timeline_event"], viewer_capabilities
        )
    if name == "message_part":
        if isinstance(projected.get("part"), dict):
            projected["part"] = _project_message_part_inplace(projected["part"], viewer_capabilities)
        if isinstance(projected.get("message"), dict):
            projected["message"] = _project_ai_message_inplace(projected["message"], viewer_capabilities)
        return name, projected
    if name in {"progress", "run_event"}:
        return name, _project_ai_run_event_inplace(projected, viewer_capabilities)
    if name in {"approval_required", "decision", "approval"}:
        return name, _project_ai_decision_response_inplace(projected, viewer_capabilities)
    # Generic defense: project any nested public AI structures that may appear.
    if isinstance(projected.get("message"), dict):
        projected["message"] = _project_ai_message_inplace(projected["message"], viewer_capabilities)
    if isinstance(projected.get("part"), dict):
        projected["part"] = _project_message_part_inplace(projected["part"], viewer_capabilities)
    if isinstance(projected.get("approval"), dict):
        schema = _schema_from_approval(projected["approval"])
        if viewer_supports_schema(schema, viewer_capabilities):
            projected["approval"] = _project_ai_approval_inplace(projected["approval"], viewer_capabilities)
        else:
            projected.pop("approval", None)
    if isinstance(projected.get("draft"), dict):
        schema = _schema_from_draft(projected["draft"])
        if viewer_supports_schema(schema, viewer_capabilities):
            projected["draft"] = _project_ai_draft_inplace(projected["draft"], viewer_capabilities)
        else:
            projected.pop("draft", None)
    if isinstance(projected.get("included"), dict):
        projected = _project_ai_chat_response_inplace(projected, viewer_capabilities)
    return name, projected


def _schema_from_draft(draft: dict[str, Any]) -> str | None:
    if not isinstance(draft, dict):
        return None
    if str(draft.get("changeset_id") or draft.get("changesetId") or "").strip():
        return CHANGESET_BUNDLE_V1
    schema = str(draft.get("schema_version") or draft.get("schemaVersion") or "").strip()
    if schema:
        return schema
    payload = draft.get("payload") if isinstance(draft.get("payload"), dict) else {}
    nested = str(payload.get("schemaVersion") or payload.get("schema_version") or "").strip()
    return nested or None


def _schema_from_approval(approval: dict[str, Any]) -> str | None:
    if not isinstance(approval, dict):
        return None
    if str(approval.get("changeset_id") or approval.get("changesetId") or "").strip():
        return CHANGESET_BUNDLE_V1
    schema = str(approval.get("draft_schema_version") or approval.get("draftSchemaVersion") or "").strip()
    if schema:
        return schema
    for key in ("initial_values", "submitted_values", "initialValues", "submittedValues"):
        values = approval.get(key)
        if isinstance(values, dict):
            found = extract_contract_schema(values)
            if found:
                return found
    return None


def _collect_contract_schemas(value: Any, *, limit: int | None = None) -> set[str]:
    found: set[str] = set()

    def visit(node: Any) -> None:
        if limit is not None and len(found) >= limit:
            return
        if isinstance(node, dict):
            for key, child in node.items():
                if key in {"schemaVersion", "schema_version", "draft_schema_version", "draftSchemaVersion"}:
                    schema = str(child or "").strip()
                    if schema in _GATED_CONTRACT_VERSIONS:
                        found.add(schema)
                        if limit is not None and len(found) >= limit:
                            return
                visit(child)
            return
        if isinstance(node, list):
            for item in node:
                visit(item)
                if limit is not None and len(found) >= limit:
                    return

    visit(value)
    return found


def _project_result_card_for_viewer(
    card: dict[str, Any],
    capabilities: DraftContractCapabilities,
    *,
    copy_on_mutate: bool = True,
) -> dict[str, Any]:
    if capabilities.supports_changeset_bundle_v1:
        return card
    data = card.get("data")
    if isinstance(data, dict) and (data.get("changeset_id") or data.get("changesetId")):
        projected_card = copy.deepcopy(card) if copy_on_mutate else card
        projected_data = projected_card.get("data")
        if isinstance(projected_data, dict):
            # Legacy clients don't know about POST /api/ai/changesets/{id}/revert;
            # never expose a clickable single-op revert button on a composite card.
            if projected_data.get("revert_availability") == "available":
                projected_data["revert_availability"] = "unsupported"
                projected_data["revertible_until"] = None
        return projected_card
    return card


def _strip_v2_commands(value: Any) -> Any:
    if isinstance(value, dict):
        schema = str(value.get("schemaVersion") or value.get("schema_version") or "").strip()
        if schema == RECIPE_COOK_V2:
            return {"schemaVersion": RECIPE_COOK_V2, "blocked": True}
        return {key: _strip_v2_commands(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_strip_v2_commands(item) for item in value]
    return value
