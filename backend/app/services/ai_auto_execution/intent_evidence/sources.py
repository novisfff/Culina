from __future__ import annotations
from copy import deepcopy
from typing import Any

from app.services.ai_auto_execution.policy_types import (
    TrustedResolutionSource,
)
from app.services.ai_auto_execution.intent_evidence.constants import (
    _ARTIFACT_READ_TOOL_NAME,
    _FAMILY_CONTEXT_TOOL_NAME,
    _IDENTITY_ONLY_TOOL_NAMES,
    _MEAL_LOG_DRAFT_TYPES,
    _PLANNING_SNAPSHOT_TOOL_NAME,
    _PURCHASABLE_DRAFT_TYPES,
    _READ_TOOL_NAMES,
    _RESOLUTION_TOOL_NAMES,
    _versions_equal,
    normalize_intent_text,
)


def trusted_sources_from_current_ui_subject(
    *,
    subject: dict[str, Any],
    family_id: str,
) -> dict[str, TrustedResolutionSource]:
    entity_ids: list[str] = []
    for key in ("food_id", "recipe_id"):
        value = str(subject.get(key) or "").strip()
        if value:
            entity_ids.append(value)
    ingredient_ids = subject.get("ingredient_ids")
    if isinstance(ingredient_ids, list):
        entity_ids.extend(str(item).strip() for item in ingredient_ids if str(item).strip())
    entity_ids = list(dict.fromkeys(entity_ids))
    if not entity_ids:
        return {}
    reference_id = "current-ui-context"
    return {
        reference_id: TrustedResolutionSource(
            kind="current_ui_context",
            reference_id=reference_id,
            family_id=family_id,
            entity_versions={entity_id: None for entity_id in entity_ids},
            entity_values={entity_id: {"entity_id": entity_id} for entity_id in entity_ids},
        )
    }

def trusted_sources_from_human_input_result(
    *,
    artifact: dict[str, Any],
    family_id: str,
) -> dict[str, TrustedResolutionSource]:
    """Trust only entities explicitly selected from the original options."""

    if artifact.get("type") != "human.input_result" or artifact.get("status") != "completed":
        return {}
    payload = artifact.get("payload") if isinstance(artifact.get("payload"), dict) else {}
    request = payload.get("request") if isinstance(payload.get("request"), dict) else {}
    options = request.get("options") if isinstance(request.get("options"), list) else []
    option_ids = {
        str(option.get("id") or "").strip()
        for option in options
        if isinstance(option, dict) and str(option.get("id") or "").strip()
    }
    selected = payload.get("selectedOptionIds") if isinstance(payload.get("selectedOptionIds"), list) else []
    selected_ids = list(dict.fromkeys(
        str(option_id).strip()
        for option_id in selected
        if str(option_id).strip() and str(option_id).strip() in option_ids
    ))
    reference_id = str(artifact.get("id") or "").strip()
    if not reference_id or not selected_ids:
        return {}
    return {
        reference_id: TrustedResolutionSource(
            kind="conversation_artifact",
            reference_id=reference_id,
            family_id=family_id,
            entity_versions={entity_id: None for entity_id in selected_ids},
            entity_values={
                entity_id: {"entity_id": entity_id, "targetId": entity_id}
                for entity_id in selected_ids
            },
        )
    }

def trusted_sources_from_tool_output(
    *,
    tool_name: str,
    tool_call_id: str | None,
    output: dict[str, Any],
    family_id: str,
) -> dict[str, TrustedResolutionSource]:
    if tool_name == _ARTIFACT_READ_TOOL_NAME:
        artifact = output.get("artifact") if isinstance(output.get("artifact"), dict) else None
        if artifact is None:
            return {}
        reference_ids = [str(artifact.get("id") or "").strip()]
        if tool_call_id:
            reference_ids.append(str(tool_call_id))
        reference_ids = list(dict.fromkeys(item for item in reference_ids if item))
        versions, values = _artifact_facts(artifact)
        if not reference_ids or not versions:
            return {}
        return {
            reference_id: TrustedResolutionSource(
                kind="conversation_artifact",
                reference_id=reference_id,
                family_id=family_id,
                entity_versions=deepcopy(versions),
                entity_values=deepcopy(values),
            )
            for reference_id in reference_ids
        }

    if not tool_call_id:
        return {}
    if tool_name == _PLANNING_SNAPSHOT_TOOL_NAME:
        # Strictly scope snapshot provenance to pending shopping items only so
        # narrow-window food/meal/plan slices cannot bypass catalog.resolve
        # disambiguation or leak historical meal dates into auto-execution.
        pending_shopping = (
            output.get("pendingShopping")
            if isinstance(output.get("pendingShopping"), dict)
            else {}
        )
        raw_items = pending_shopping.get("items")
        pending_count = pending_shopping.get("pendingCount")
        if (
            not isinstance(raw_items, list)
            or not isinstance(pending_count, int)
            or isinstance(pending_count, bool)
            or pending_count > len(raw_items)
        ):
            # Fail closed when pendingShopping is missing count metadata or
            # truncated by itemLimit so same-title duplicates outside the slice
            # cannot be mistaken for an unambiguous match.
            return {}
        versions: dict[str, int | str | None] = {}
        values: dict[str, dict[str, Any]] = {}
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            entity_id = str(item.get("id") or "").strip()
            if not entity_id:
                continue
            if "rowVersion" in item:
                version = item.get("rowVersion")
            elif "row_version" in item:
                version = item.get("row_version")
            else:
                version = None
            versions[entity_id] = version
            title = normalize_intent_text(item.get("title"))
            values[entity_id] = {
                "entity_id": entity_id,
                **({"text": title} if title else {}),
            }
        return _trusted_tool_source(
            reference_id=str(tool_call_id),
            family_id=family_id,
            versions=versions,
            values=values,
            allowed_draft_types=_PURCHASABLE_DRAFT_TYPES,
        )
    if tool_name == _FAMILY_CONTEXT_TOOL_NAME:
        raw_members = output.get("members")
        if not isinstance(raw_members, list):
            return {}
        versions: dict[str, int | str | None] = {}
        values: dict[str, dict[str, Any]] = {}
        for member in raw_members:
            if not isinstance(member, dict):
                continue
            member_user_id = str(member.get("userId") or "").strip()
            if not member_user_id:
                continue
            display_name = normalize_intent_text(member.get("displayName"))
            versions[member_user_id] = None
            values[member_user_id] = {
                "entity_id": member_user_id,
                **({"text": display_name} if display_name else {}),
            }
        return _trusted_tool_source(
            reference_id=str(tool_call_id),
            family_id=family_id,
            versions=versions,
            values=values,
            allowed_draft_types=_MEAL_LOG_DRAFT_TYPES,
        )
    if tool_name in _RESOLUTION_TOOL_NAMES:
        # Fail closed: narrowed `foodTypes` filters are model-chosen and cannot
        # disambiguate ambiguous same-name foods on behalf of the user.
        if output.get("filteredByFoodTypes") is True:
            return {}
        allowed_draft_types: frozenset[str] | None = None
        is_purchasable_resolve = False
        if tool_name == "catalog.resolve":
            resolve_kind = output.get("kind")
            if resolve_kind == "purchasable":
                # Fail closed: `purchasable` implicitly subsets Foods to
                # PURCHASABLE_FOOD_TYPES and must not disambiguate non-shopping
                # food drafts (e.g. food_profile, meal_log, meal_plan).
                allowed_draft_types = _PURCHASABLE_DRAFT_TYPES
                is_purchasable_resolve = True
            elif resolve_kind not in {"ingredient", "food"}:
                return {}
        versions: dict[str, int | str | None] = {}
        values: dict[str, dict[str, Any]] = {}
        missing_names: set[str] = set()
        for result in output.get("results") or []:
            if not isinstance(result, dict):
                continue
            status = result.get("status")
            if is_purchasable_resolve and status == "missing":
                raw_candidates = result.get("candidates")
                if not raw_candidates:
                    missing_name = normalize_intent_text(result.get("name"))
                    if missing_name:
                        missing_names.add(missing_name)
                continue
            # Fail closed: only unambiguous single exact matches may become
            # trusted auto-execution identities; semantic/ambiguous candidates
            # must require explicit user confirmation.
            if status != "exact":
                continue
            candidates = [
                candidate
                for candidate in (result.get("candidates") or [])
                if isinstance(candidate, dict)
            ]
            if len(candidates) != 1:
                continue
            candidate = candidates[0]
            if candidate.get("matchType") != "exact":
                continue
            entity_id = str(candidate.get("id") or "").strip()
            if entity_id:
                if "rowVersion" in candidate:
                    version = candidate.get("rowVersion")
                elif "row_version" in candidate:
                    version = candidate.get("row_version")
                else:
                    version = None
                versions[entity_id] = version
                candidate_name = normalize_intent_text(candidate.get("name"))
                values[entity_id] = {
                    "entity_id": entity_id,
                    **({"text": candidate_name} if candidate_name else {}),
                }
        return _trusted_tool_source(
            reference_id=str(tool_call_id),
            family_id=family_id,
            versions=versions,
            values=values,
            allowed_draft_types=allowed_draft_types,
            missing_names=frozenset(missing_names),
        )
    if tool_name not in _READ_TOOL_NAMES:
        return {}
    items: list[dict[str, Any]] = []
    if isinstance(output.get("item"), dict):
        items.append(output["item"])
    if isinstance(output.get("items"), list):
        items.extend(item for item in output["items"] if isinstance(item, dict))
    versions: dict[str, int | str | None] = {}
    values: dict[str, dict[str, Any]] = {}
    for item in items:
        _collect_tool_item_facts(
            item,
            versions=versions,
            values=values,
            identity_only=tool_name in _IDENTITY_ONLY_TOOL_NAMES,
        )
    return _trusted_tool_source(
        reference_id=str(tool_call_id),
        family_id=family_id,
        versions=versions,
        values=values,
    )

def _resolve_trusted_source(
    *,
    source: dict[str, Any],
    family_id: str,
    trusted_sources: dict[str, TrustedResolutionSource],
    draft_type: str | None = None,
) -> TrustedResolutionSource | None:
    reference_id = str(source.get("referenceId") or "")
    entity_id = str(source.get("entityId") or "")
    trusted = trusted_sources.get(reference_id)
    if trusted is None:
        return None
    if trusted.reference_id != reference_id or trusted.family_id != family_id:
        return None
    if trusted.allowed_draft_types is not None and (
        draft_type is None or draft_type not in trusted.allowed_draft_types
    ):
        return None
    if trusted.kind != source.get("kind") or entity_id not in trusted.entity_versions:
        return None
    trusted_version = trusted.entity_versions.get(entity_id)
    declared_version = source.get("rowVersion")
    if trusted_version is not None:
        # rowVersion is server provenance, not a model-authored fact.  Accept
        # an omitted/null declaration and persist the trusted value back into
        # the normalized evidence.  A non-null declaration remains checked so
        # the model cannot forge a version boundary.
        if declared_version is None:
            source["rowVersion"] = trusted_version
        elif not _versions_equal(declared_version, trusted_version):
            return None
    elif declared_version is not None:
        # A source that has no server version (for example a candidate
        # resolver or current UI identity) cannot be upgraded by the model.
        return None
    return trusted

def _collect_tool_item_facts(
    item: dict[str, Any],
    *,
    versions: dict[str, int | str | None],
    values: dict[str, dict[str, Any]],
    identity_only: bool = False,
) -> None:
    entity_id = str(item.get("id") or "").strip()
    if "rowVersion" in item:
        version = item.get("rowVersion")
    elif "row_version" in item:
        version = item.get("row_version")
    else:
        version = None
    if entity_id:
        versions[entity_id] = version
        values[entity_id] = (
            {"entity_id": entity_id}
            if identity_only
            else _allowlisted_facts(item, entity_id=entity_id)
        )
    for linked_key in ("foodId", "ingredientId", "recipeId"):
        linked_id = str(item.get(linked_key) or "").strip()
        if linked_id:
            versions.setdefault(linked_id, None)
            values.setdefault(linked_id, {"entity_id": linked_id})
    for collection_key in ("foods", "foodEntries"):
        if identity_only:
            break
        collection = item.get(collection_key)
        if not isinstance(collection, list):
            continue
        for entry in collection:
            if not isinstance(entry, dict):
                continue
            entry_id = str(entry.get("id") or "").strip()
            food_id = str(entry.get("foodId") or "").strip()
            if entry_id:
                versions[entry_id] = version
                values[entry_id] = _allowlisted_facts(entry, entity_id=entry_id)
            if food_id:
                versions.setdefault(food_id, None)
                food_values = values.setdefault(food_id, {"entity_id": food_id})
                for key in ("rating", "servings"):
                    if key in entry:
                        food_values[key] = entry[key]

def _trusted_tool_source(
    *,
    reference_id: str,
    family_id: str,
    versions: dict[str, int | str | None],
    values: dict[str, dict[str, Any]],
    allowed_draft_types: frozenset[str] | None = None,
    missing_names: frozenset[str] = frozenset(),
) -> dict[str, TrustedResolutionSource]:
    if not versions and not missing_names:
        return {}
    return {
        reference_id: TrustedResolutionSource(
            kind="tool_result",
            reference_id=reference_id,
            family_id=family_id,
            entity_versions=versions,
            entity_values=values,
            allowed_draft_types=allowed_draft_types,
            missing_names=missing_names,
        )
    }

def _artifact_facts(artifact: dict[str, Any]) -> tuple[dict[str, int | str | None], dict[str, dict[str, Any]]]:
    artifact_version = artifact.get("version") or artifact.get("draftVersion")
    payload = artifact.get("payload")
    if not isinstance(payload, dict):
        initial_values = artifact.get("initialValues")
        if isinstance(initial_values, dict):
            payload_candidates = [item for item in initial_values.values() if isinstance(item, dict)]
            payload = payload_candidates[0] if payload_candidates else None
    if not isinstance(payload, dict):
        return {}, {}
    versions: dict[str, int | str | None] = {}
    values: dict[str, dict[str, Any]] = {}

    def add(
        entity_id: Any,
        record: dict[str, Any],
        *,
        path_prefix: str | None = None,
        identity_path: str | None = None,
    ) -> None:
        normalized_id = str(entity_id or "").strip()
        if not normalized_id:
            return
        versions[normalized_id] = artifact_version
        path_facts = _allowlisted_path_facts(record, path_prefix=path_prefix) if path_prefix else {}
        if identity_path:
            path_facts[identity_path] = normalized_id
        values[normalized_id] = {
            **values.get(normalized_id, {}),
            **_allowlisted_facts(record, entity_id=normalized_id),
            **path_facts,
        }

    add(
        payload.get("targetId"),
        payload.get("payload") if isinstance(payload.get("payload"), dict) else payload,
        path_prefix="payload",
        identity_path="targetId",
    )
    nested_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    for index, item in enumerate(nested_payload.get("foods") or []):
        if isinstance(item, dict):
            add(
                item.get("foodId"),
                item,
                path_prefix=f"payload.foods[{index}]",
                identity_path=f"payload.foods[{index}].foodId",
            )
    for index, item in enumerate(nested_payload.get("foodEntryRatings") or []):
        if isinstance(item, dict):
            add(
                item.get("id"),
                item,
                path_prefix=f"payload.foodEntryRatings[{index}]",
                identity_path=f"payload.foodEntryRatings[{index}].id",
            )
    for index, operation in enumerate(payload.get("operations") or []):
        if not isinstance(operation, dict):
            continue
        operation_payload = operation.get("payload") if isinstance(operation.get("payload"), dict) else {}
        operation_identity_key = next(
            (
                key
                for key in ("food_id", "foodId", "ingredient_id", "ingredientId")
                if operation_payload.get(key)
            ),
            None,
        )
        operation_target_id = operation.get("targetId")
        add(
            operation_target_id
            or (operation_payload.get(operation_identity_key) if operation_identity_key else None),
            operation_payload,
            path_prefix=f"operations[{index}].payload",
            identity_path=(
                f"operations[{index}].targetId"
                if operation_target_id
                else (
                    f"operations[{index}].payload.{operation_identity_key}"
                    if operation_identity_key
                    else None
                )
            ),
        )
    for index, item in enumerate(payload.get("items") or []):
        if not isinstance(item, dict):
            continue
        item_target_id = item.get("targetId")
        if item_target_id:
            add(
                item_target_id,
                item,
                path_prefix=f"items[{index}]",
                identity_path=f"items[{index}].targetId",
            )
    return versions, values

def _allowlisted_facts(record: dict[str, Any], *, entity_id: str) -> dict[str, Any]:
    facts: dict[str, Any] = {"entity_id": entity_id}
    aliases = {
        "quantity": ("quantity",),
        "unit": ("unit", "stockUnit"),
        "date": ("date",),
        "meal_type": ("mealType", "meal_type"),
        "rating": ("rating",),
        "servings": ("servings",),
        "boolean_direction": ("favorite", "done"),
        "text": ("title", "name", "foodName"),
    }
    for fact_key, record_keys in aliases.items():
        for record_key in record_keys:
            if record_key in record and record[record_key] is not None:
                facts[fact_key] = record[record_key]
                break
    return facts

def _allowlisted_path_facts(record: dict[str, Any], *, path_prefix: str) -> dict[str, Any]:
    facts: dict[str, Any] = {}
    for field_name in (
        "quantity",
        "unit",
        "date",
        "mealType",
        "rating",
        "servings",
        "favorite",
        "done",
        "title",
        "name",
    ):
        if field_name in record and record[field_name] is not None:
            facts[f"{path_prefix}.{field_name}"] = record[field_name]
    return facts
