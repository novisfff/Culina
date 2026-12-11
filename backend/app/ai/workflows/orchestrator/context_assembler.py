from __future__ import annotations

import json
import re
from dataclasses import replace
from typing import Any

from app.ai.runtime.messages import format_image_ref_text
from app.ai.runtime.provider import ProviderUserContent, ProviderUserInput
from app.ai.skills.base import SkillContext
from app.ai.skills.shared import conversation_artifacts
from app.ai.tools.base import ToolDefinition
from app.ai.tools.catalog.intent import skill_inject_request_schema
from app.ai.workflows.compact_context import compact_artifacts, compact_conversation, compact_previous_results
from app.ai.workflows.orchestrator.profiles import (
    DEFAULT_ORCHESTRATOR_PROFILE,
    OrchestratorBudgetConfig,
    OrchestratorCapabilityPolicy,
    profile_state_value,
)
from app.ai.workflows.orchestrator.prompts import (
    DEFAULT_ORCHESTRATOR_PROMPT,
    build_orchestrator_system_prompt,
    build_prompt_contract_metadata,
)
from app.ai.workflows.orchestrator.skill_injection import SkillInjectionManager
from app.ai.workflows.orchestrator.state import OrchestratorRunState
from app.services.clock import DEFAULT_FAMILY_TIMEZONE, now_for_family

_RUNTIME_CONTEXT_TAG_RE = re.compile(
    r"\n*<runtime_context>\s*(\{[^\n]*\})\s*</runtime_context>\s*\Z",
)


def _suggested_meal_type(local_hour: int) -> str:
    if 5 <= local_hour < 10:
        return "breakfast"
    if 10 <= local_hour < 15:
        return "lunch"
    if 17 <= local_hour < 22:
        return "dinner"
    return "snack"


def _time_context(family_id: str) -> dict[str, str]:
    local_now = now_for_family(family_id)
    # Truncate to minute precision so KV prefix / runtime metadata avoids sub-minute churn.
    minute_now = local_now.replace(second=0, microsecond=0)
    return {
        "timezone": DEFAULT_FAMILY_TIMEZONE,
        "localDate": minute_now.date().isoformat(),
        "localTimeMinute": minute_now.isoformat(),
        "suggestedMealType": _suggested_meal_type(minute_now.hour),
    }


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _canonical_runtime_context_json(value: Any) -> str:
    # Escape angle brackets via standard JSON Unicode escapes so no field value
    # can ever close or spoof `<runtime_context>...</runtime_context>`.
    return _canonical_json(value).replace("<", "\\u003c").replace(">", "\\u003e")


def _stable_prefix_messages(subject: dict[str, Any]) -> list[str]:
    extra = subject.get("extra") if isinstance(subject, dict) and isinstance(subject.get("extra"), dict) else {}
    stable_context = extra.get("stableContext") if isinstance(extra, dict) else None
    if not isinstance(stable_context, dict):
        return []
    return [
        _canonical_json(
            {
                "type": "stableSubject",
                "subject": stable_context,
            }
        )
    ]


def _runtime_subject(subject: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(subject, dict):
        return {}
    extra = subject.get("extra") if isinstance(subject, dict) and isinstance(subject.get("extra"), dict) else {}
    runtime_context = extra.get("runtimeContext") if isinstance(extra, dict) else None
    runtime_subject = {
        key: value
        for key, value in subject.items()
        if key != "extra"
    }
    if isinstance(runtime_context, dict):
        runtime_subject["runtimeContext"] = runtime_context
        return runtime_subject
    runtime_extra = {
        key: value
        for key, value in extra.items()
        if key != "stableContext"
    }
    if runtime_extra:
        runtime_subject["extra"] = runtime_extra
    return runtime_subject


def _with_compact_ui_action_schema(definition: ToolDefinition) -> ToolDefinition:
    properties = definition.input_schema.get("properties") if isinstance(definition.input_schema, dict) else {}
    if not isinstance(properties, dict) or "actions" not in properties:
        return definition
    compact_properties = {"actions": properties["actions"]}
    if "requiresConfirmation" in properties:
        compact_properties["requiresConfirmation"] = properties["requiresConfirmation"]
    return replace(
        definition,
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["actions"],
            "properties": compact_properties,
        },
    )


_CHANGESET_TOOL_NAMES = frozenset({"changeset.update_item", "changeset.remove_item", "changeset.submit"})


def _continuation_state_schemas_for_tool(
    definition: ToolDefinition,
    *,
    injection_manager: SkillInjectionManager,
    active_skill_keys: list[str],
    capability_policy: OrchestratorCapabilityPolicy,
) -> tuple[str, ...]:
    if definition.side_effect != "draft":
        return ()
    owner_keys = set(injection_manager.skill_keys_for_tool(definition.name, active_skill_keys))
    if not owner_keys:
        return ()
    tool_draft_types = set(definition.draft_types or ())
    matched: set[str] = set()
    for source_skill_key in active_skill_keys:
        if not capability_policy.allows_skill(source_skill_key):
            continue
        manifest = injection_manager.skill_registry.get(source_skill_key).manifest
        for handoff in manifest.handoffs.values():
            if not (
                capability_policy.allows_skill(handoff.target_skill)
                and capability_policy.allows_skill(handoff.resume_skill)
            ):
                continue
            if handoff.carrier == "source":
                if source_skill_key in owner_keys:
                    matched.add(handoff.state_schema)
            else:
                if handoff.target_skill in owner_keys and handoff.required_draft_type in tool_draft_types:
                    matched.add(handoff.state_schema)
    return tuple(sorted(matched))


def visible_tools(
    definitions: list[ToolDefinition],
    *,
    injection_manager: SkillInjectionManager,
    state: OrchestratorRunState,
) -> list[ToolDefinition]:
    """Return canonically sorted provider-visible tools with a stable `skill.inject` schema.

    Unlike the deleted `tool_schemas.py`, `skill.inject` never mutates `maxItems`
    or disappears mid-run, preserving KV prefix cache stability across steps.
    Conditional tools (`workspace.read_tape_entry`, `workspace.read_artifact`,
    `changeset.*`) use monotonic flags so they transition at most once per run.
    """
    allowed_skill_keys = sorted(
        key
        for key in injection_manager.skill_registry.keys()
        if state.capability_policy.allows_skill(key)
    )
    static_max_skills = max(1, int(state.base_budget_config.max_business_skills_per_run or 1))
    allow_changeset_tools = state.active_changeset_id is not None or state.ever_had_active_changeset
    resolved: list[ToolDefinition] = []
    for definition in definitions:
        if definition.name == "workspace.read_tape_entry" and not state.has_offloaded_tape_entries:
            continue
        if definition.name in _CHANGESET_TOOL_NAMES and not allow_changeset_tools:
            continue
        if definition.name == "workspace.read_artifact" and not state.has_readable_artifacts:
            continue
        if definition.name == "ui.propose_actions" and state.profile_key == "recipe_cook_page":
            resolved.append(_with_compact_ui_action_schema(definition))
        elif definition.name == "skill.inject":
            if not state.capability_policy.allows_dynamic_skill_injection():
                continue
            resolved.append(
                replace(
                    definition,
                    input_schema=skill_inject_request_schema(
                        allowed_skill_keys,
                        max_items=static_max_skills,
                    ),
                )
            )
        elif definition.side_effect == "draft":
            matched_schemas = _continuation_state_schemas_for_tool(
                definition,
                injection_manager=injection_manager,
                active_skill_keys=state.active_skill_keys,
                capability_policy=state.capability_policy,
            )
            expose_continuation = bool(matched_schemas)
            if (
                definition.expose_continuation != expose_continuation
                or definition.continuation_state_schemas != matched_schemas
            ):
                resolved.append(
                    replace(
                        definition,
                        expose_continuation=expose_continuation,
                        continuation_state_schemas=matched_schemas,
                    )
                )
            else:
                resolved.append(definition)
        else:
            resolved.append(definition)
    resolved.sort(key=lambda item: item.name)
    return resolved


def parse_runtime_context(user: ProviderUserContent) -> dict[str, Any]:
    """Extract the structured Layer-2 `<runtime_context>` payload from an assembled prompt."""
    raw = user.text if isinstance(user, ProviderUserInput) else str(user)
    match = _RUNTIME_CONTEXT_TAG_RE.search(raw)
    if match:
        try:
            parsed = json.loads(match.group(1))
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    return {}


def extract_current_user_text(user: ProviderUserContent) -> str:
    """Return the user's natural-language prompt without the trailing `<runtime_context>` tag."""
    raw = user.text if isinstance(user, ProviderUserInput) else str(user)
    match = _RUNTIME_CONTEXT_TAG_RE.search(raw)
    if match:
        return raw[: match.start()].strip()
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and isinstance(parsed.get("currentMessage"), str):
            return parsed["currentMessage"]
    except Exception:
        pass
    return raw.strip()


def _format_history_entry_content(
    entry: dict[str, Any],
    *,
    include_artifacts: bool,
) -> str:
    parts: list[str] = []
    content = str(entry.get("content") or "").strip()
    if content:
        parts.append(content)
    attachments = entry.get("attachments")
    if isinstance(attachments, list):
        for item in attachments:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "image":
                media_id = str(item.get("mediaId") or item.get("media_id") or "").strip() or "unknown"
                alt = str(item.get("alt") or "").strip()
                parts.append(
                    format_image_ref_text(
                        media_id=media_id,
                        extracted_summary=alt,
                        offloaded=True,
                    )
                )
    if include_artifacts:
        artifacts = entry.get("artifacts")
        if isinstance(artifacts, list) and artifacts:
            parts.append("[artifacts] " + _canonical_json(artifacts))
    return "\n".join(parts).strip()


class ContextAssembler:
    """Three-layer Append-Only native multi-turn context assembler (Spec §5.1–§5.3)."""

    def __init__(self, injection_manager: SkillInjectionManager) -> None:
        self.injection_manager = injection_manager

    def profile_state(self, context: SkillContext) -> dict[str, Any]:
        return context.orchestrator_profile or DEFAULT_ORCHESTRATOR_PROFILE.to_state()

    def capability_policy(self, profile_state: dict[str, Any]) -> OrchestratorCapabilityPolicy:
        value = profile_state_value(profile_state, "capabilityPolicy", "capability_policy")
        return OrchestratorCapabilityPolicy.from_state(value if isinstance(value, dict) else None)

    def budget_config(
        self,
        profile_state: dict[str, Any],
        capability_policy: OrchestratorCapabilityPolicy,
    ) -> OrchestratorBudgetConfig:
        value = profile_state_value(profile_state, "budgetConfig", "budget_config")
        return OrchestratorBudgetConfig.from_state(value if isinstance(value, dict) else None).for_capability_policy(
            capability_policy
        )

    def _system_prompt_inputs(
        self,
        context: SkillContext,
        active_skill_keys: list[str],
    ) -> dict[str, Any]:
        canonical_skill_keys = sorted(dict.fromkeys(active_skill_keys))
        bundles = self.injection_manager.bundles_for(canonical_skill_keys)
        allowed_draft_types = sorted(self.injection_manager.allowed_draft_types(canonical_skill_keys))
        profile_state = self.profile_state(context)
        capability_policy = self.capability_policy(profile_state)
        include_draft_contract = capability_policy.exposes_draft_contract(
            has_draft_capability=bool(allowed_draft_types)
        )
        catalog_records = (
            sorted(
                self.injection_manager.routing_records(capability_policy),
                key=lambda record: str(record.get("key") or ""),
            )
            if capability_policy.exposes_catalog_records()
            else []
        )
        return {
            "context": context,
            "catalog_records": catalog_records,
            "injected_skill_records": [bundle.manifest_record for bundle in bundles],
            "injected_skill_instruction_sections": [
                f"# {bundle.display_name} ({bundle.key})\n\n{bundle.instructions}"
                for bundle in bundles
                if bundle.instructions
            ],
            "allowed_draft_types": allowed_draft_types,
            "profile_state": profile_state,
            "include_catalog_records": capability_policy.exposes_catalog_records(),
            "include_dynamic_injection_contract": capability_policy.exposes_dynamic_injection_contract(),
            "include_plan_progress_contract": "plan.update" in capability_policy.base_tools,
            "include_draft_contract": include_draft_contract,
            "include_allowed_draft_types": include_draft_contract,
            "include_injected_skill_records": capability_policy.exposes_dynamic_injection_contract(),
            "artifact_context_policy": capability_policy.artifact_context,
        }

    def prompt_contract_metadata(
        self,
        context: SkillContext,
        active_skill_keys: list[str],
    ) -> dict[str, Any]:
        inputs = self._system_prompt_inputs(context, active_skill_keys)
        return build_prompt_contract_metadata(
            context=inputs["context"],
            catalog_records=inputs["catalog_records"],
            injected_skill_records=inputs["injected_skill_records"],
            allowed_draft_types=inputs["allowed_draft_types"],
            profile_state=inputs["profile_state"],
            include_catalog_records=inputs["include_catalog_records"],
            include_dynamic_injection_contract=inputs["include_dynamic_injection_contract"],
            include_plan_progress_contract=inputs["include_plan_progress_contract"],
            include_draft_contract=inputs["include_draft_contract"],
            include_allowed_draft_types=inputs["include_allowed_draft_types"],
            artifact_context_policy=inputs["artifact_context_policy"],
        )

    def system_prompt(self, context: SkillContext, active_skill_keys: list[str]) -> str:
        inputs = self._system_prompt_inputs(context, active_skill_keys)
        return build_orchestrator_system_prompt(
            config=DEFAULT_ORCHESTRATOR_PROMPT,
            **inputs,
        )

    def runtime_context(
        self,
        context: SkillContext,
        active_skill_keys: list[str],
        injection_history: list[dict[str, Any]],
        capability_policy: OrchestratorCapabilityPolicy | None = None,
    ) -> dict[str, Any]:
        capability_policy = capability_policy or self.capability_policy(self.profile_state(context))
        allowed_draft_types = sorted(self.injection_manager.allowed_draft_types(active_skill_keys))
        include_draft_artifacts = capability_policy.artifact_context == "all"
        include_artifacts = capability_policy.artifact_context != "hidden"
        has_stable_prefix = bool(_stable_prefix_messages(context.subject))
        subject_payload = _runtime_subject(context.subject) if has_stable_prefix else context.subject

        runtime_ctx: dict[str, Any] = {
            "timeContext": _time_context(context.family_id),
            "quickTask": context.quick_task,
            "subject": subject_payload,
            "currentAttachments": list(context.current_message_attachments),
            "injectedSkills": list(active_skill_keys),
            "injectionHistory": list(injection_history),
            "artifacts": compact_artifacts(
                conversation_artifacts(context),
                include_draft_artifacts=include_draft_artifacts,
            )
            if include_artifacts
            else [],
            "previousResults": compact_previous_results(
                context.previous_results,
                include_draft_artifacts=include_draft_artifacts,
            )
            if include_artifacts
            else [],
            "currentRunArtifacts": compact_artifacts(
                context.current_run_artifacts,
                include_draft_artifacts=include_draft_artifacts,
            )
            if include_artifacts
            else [],
        }
        if capability_policy.exposes_draft_contract(has_draft_capability=bool(allowed_draft_types)):
            runtime_ctx["allowedDraftTypes"] = allowed_draft_types
        audience_scope = str(getattr(context, "audience_scope", "") or "family")
        runtime_ctx["audienceScope"] = "private" if audience_scope == "private" else "family"
        if isinstance(getattr(context, "family_memories", None), list) and context.family_memories:
            runtime_ctx["familyMemories"] = [dict(item) for item in context.family_memories if isinstance(item, dict)]
        if isinstance(getattr(context, "reverted_operations", None), list) and context.reverted_operations:
            runtime_ctx["revertedOperations"] = [
                dict(item) for item in context.reverted_operations if isinstance(item, dict)
            ]
        if isinstance(context.plan_state, dict) and context.plan_state.get("steps"):
            runtime_ctx["planState"] = dict(context.plan_state)
        if isinstance(context.active_changeset, dict) and context.active_changeset.get("changesetId"):
            runtime_ctx["activeChangeset"] = dict(context.active_changeset)
        return runtime_ctx

    def assemble_messages(
        self,
        context: SkillContext,
        active_skill_keys: list[str],
        injection_history: list[dict[str, Any]],
        capability_policy: OrchestratorCapabilityPolicy | None = None,
    ) -> tuple[list[str], list[dict[str, Any]], dict[str, Any]]:
        capability_policy = capability_policy or self.capability_policy(self.profile_state(context))
        include_draft_artifacts = capability_policy.artifact_context == "all"
        include_artifacts = capability_policy.artifact_context != "hidden"

        prefix_messages = _stable_prefix_messages(context.subject)
        runtime_ctx = self.runtime_context(
            context,
            active_skill_keys,
            injection_history,
            capability_policy,
        )

        compacted_history = compact_conversation(
            context.conversation,
            include_draft_artifacts=include_draft_artifacts,
        )
        # Strip trailing pre-created empty assistant placeholder(s) that
        # UserMessagePreparer inserts before running the turn.
        while compacted_history and compacted_history[-1].get("role") == "assistant":
            tail = compacted_history[-1]
            tail_rendered = _format_history_entry_content(tail, include_artifacts=include_artifacts)
            if not tail_rendered:
                compacted_history = compacted_history[:-1]
            else:
                break

        # Drop the trailing duplicate of the current user turn (text match or
        # image-only upload placeholder with identical attachment mediaIds) so we
        # never duplicate the current turn or prematurely emit offloaded image_ref.
        current_text_clean = str(context.current_message or "").strip()
        if compacted_history and compacted_history[-1].get("role") == "user":
            last_user = compacted_history[-1]
            has_artifacts = bool(include_artifacts and last_user.get("artifacts"))
            last_content = str(last_user.get("content") or "").strip()
            current_media_ids = {
                str(item.get("mediaId") or item.get("media_id") or "").strip()
                for item in (context.current_message_attachments or [])
                if isinstance(item, dict) and str(item.get("mediaId") or item.get("media_id") or "").strip()
            }
            last_media_ids = {
                str(item.get("mediaId") or item.get("media_id") or "").strip()
                for item in (last_user.get("attachments") or [])
                if isinstance(item, dict) and str(item.get("mediaId") or item.get("media_id") or "").strip()
            }
            same_text = bool(current_text_clean) and last_content == current_text_clean
            same_image_only_turn = (
                not current_text_clean
                and bool(current_media_ids)
                and last_media_ids == current_media_ids
                and (not last_content or last_content == f"上传了 {len(current_media_ids)} 张图片")
            )
            if not has_artifacts and (same_text or same_image_only_turn):
                compacted_history = compacted_history[:-1]

        messages: list[dict[str, Any]] = []
        summary = context.conversation_summary if isinstance(context.conversation_summary, dict) else None
        summary_text = str(summary.get("summaryText") or "").strip() if summary else ""
        if summary_text:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "<conversation_summary>\n"
                        f"{summary_text}\n"
                        "</conversation_summary>"
                    ),
                }
            )
            messages.append(
                {
                    "role": "assistant",
                    "content": "已了解此前对话要点，我会结合最新家庭上下文继续协助。",
                }
            )
        for entry in compacted_history:
            role = "assistant" if entry.get("role") == "assistant" else "user"
            rendered = _format_history_entry_content(entry, include_artifacts=include_artifacts)
            if rendered:
                messages.append({"role": role, "content": rendered})

        runtime_block = "<runtime_context>\n" + _canonical_runtime_context_json(runtime_ctx) + "\n</runtime_context>"
        if current_text_clean:
            current_user_content = f"{current_text_clean}\n\n{runtime_block}"
        else:
            current_user_content = runtime_block
        messages.append({"role": "user", "content": current_user_content})
        return prefix_messages, messages, runtime_ctx

    def provider_user_input(
        self,
        context: SkillContext,
        active_skill_keys: list[str],
        injection_history: list[dict[str, Any]],
        capability_policy: OrchestratorCapabilityPolicy | None = None,
    ) -> ProviderUserInput:
        prefix_messages, messages, _runtime_ctx = self.assemble_messages(
            context,
            active_skill_keys,
            injection_history,
            capability_policy,
        )
        return ProviderUserInput(
            text=str(messages[-1]["content"]),
            images=list(context.current_message_images),
            prefix_messages=prefix_messages,
            messages=messages,
        )
