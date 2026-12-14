from __future__ import annotations

from functools import lru_cache

from app.ai.skills.base import BaseSkill, SkillManifest
from app.ai.skills.loader import load_skill_catalog
from app.ai.skills.state_schemas import CONTINUATION_STATE_SCHEMAS
from app.ai.tools.registry import build_workspace_tool_registry


_ATTACHMENT_BINDING_POLICIES = {
    "food_profile": (
        ("image",),
        ("draft_media_binding", "image_generation_reference"),
        ("media_ids",),
    ),
    "ingredient_profile": (
        ("image",),
        ("draft_media_binding", "image_generation_reference"),
        ("media_ids",),
    ),
    "recipe_draft": (
        ("image",),
        ("draft_media_binding", "image_generation_reference"),
        ("media_ids", "step_images"),
    ),
    "meal_log": (
        ("image",),
        ("draft_media_binding",),
        ("mediaIds",),
    ),
}
_ATTACHMENT_USAGES = {"draft_media_binding", "image_generation_reference"}


class SkillRegistry:
    def __init__(self) -> None:
        self._skills: dict[str, BaseSkill] = {}

    def register(self, skill: BaseSkill) -> None:
        if skill.manifest.key in self._skills:
            raise ValueError(f"Duplicate skill key registered: {skill.manifest.key}")
        self._skills[skill.manifest.key] = skill

    def get(self, key: str) -> BaseSkill:
        return self._skills[key]

    def keys(self) -> set[str]:
        return set(self._skills)

    def list(self) -> list[BaseSkill]:
        return list(self._skills.values())

    def list_manifests(self) -> list[SkillManifest]:
        return [skill.manifest for skill in self._skills.values()]

    def validate_contracts(self, tool_registry) -> None:
        del tool_registry
        for skill in self.list():
            manifest = skill.manifest
            self._validate_attachment_policy(manifest)
            for reason, handoff in manifest.handoffs.items():
                if handoff.target_skill not in self._skills:
                    raise ValueError(
                        f"Skill {manifest.key} handoff {reason} references unknown target Skill "
                        f"{handoff.target_skill}"
                    )
                if handoff.resume_skill not in self._skills:
                    raise ValueError(
                        f"Skill {manifest.key} handoff {reason} references unknown resume Skill "
                        f"{handoff.resume_skill}"
                    )
                target = self.get(handoff.target_skill).manifest
                if handoff.required_draft_type not in target.draft_types:
                    raise ValueError(
                        f"Skill {manifest.key} handoff {reason} requires undeclared target draft type "
                        f"{handoff.required_draft_type}"
                    )
                if handoff.state_schema not in CONTINUATION_STATE_SCHEMAS:
                    raise ValueError(
                        f"Skill {manifest.key} handoff {reason} references unknown state schema "
                        f"{handoff.state_schema}"
                    )

    @staticmethod
    def _validate_attachment_policy(manifest: SkillManifest) -> None:
        policy = manifest.attachment_policy
        if not policy.current_message_only or not policy.explicit_user_intent_required:
            raise ValueError(
                f"Skill {manifest.key} attachment policy must be current-message-only and explicit user intent"
            )

        expected_policy = _ATTACHMENT_BINDING_POLICIES.get(manifest.key)
        declared_groups = (
            bool(policy.accepted_kinds),
            bool(policy.usages),
            bool(policy.bindable_fields),
        )
        if any(declared_groups) and not all(declared_groups):
            raise ValueError(
                f"Skill {manifest.key} attachment kinds, usages, and binding fields must be all empty or all non-empty"
            )
        if not any(declared_groups):
            return
        if expected_policy is None:
            raise ValueError(
                f"Skill {manifest.key} cannot declare attachment kinds, usages, or binding fields"
            )

        expected_kinds, expected_usages, expected_fields = expected_policy
        if policy.bindable_fields != expected_fields:
            raise ValueError(
                f"Skill {manifest.key} cannot bind attachment fields: {', '.join(policy.bindable_fields)}"
            )
        if policy.accepted_kinds != expected_kinds:
            raise ValueError(f"Skill {manifest.key} may accept only image attachments for binding")
        unknown_usages = sorted(set(policy.usages) - _ATTACHMENT_USAGES)
        if unknown_usages:
            raise ValueError(
                f"Skill {manifest.key} has unsupported attachment usages: {', '.join(unknown_usages)}"
            )
        if policy.usages != expected_usages:
            raise ValueError(
                f"Skill {manifest.key} attachment policy must exactly match its declared contract"
            )


@lru_cache(maxsize=1)
def _cached_workspace_skills() -> tuple[BaseSkill, ...]:
    from app.services.ai_auto_execution.policy_registry import auto_execution_policy_registry

    registry = SkillRegistry()
    tool_registry = build_workspace_tool_registry()
    for skill in load_skill_catalog(
        tool_registry=tool_registry,
        auto_execution_policy_registry=auto_execution_policy_registry,
    ):
        registry.register(skill)
    registry.validate_contracts(tool_registry)
    return tuple(registry.list())


def build_workspace_skill_registry() -> SkillRegistry:
    """Return a fresh mutable SkillRegistry populated from the validated cached catalog."""
    registry = SkillRegistry()
    registry._skills = {skill.manifest.key: skill for skill in _cached_workspace_skills()}
    return registry
