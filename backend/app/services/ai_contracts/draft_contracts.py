from __future__ import annotations

from dataclasses import dataclass

RECIPE_COOK_V2 = "recipe_cook_operation.v2"
RECIPE_COOK_ACCEPTED_VERSIONS = frozenset({RECIPE_COOK_V2})
RECIPE_COOK_GENERATED_VERSION = RECIPE_COOK_V2
RECIPE_COOK_PROJECTION_VERSION = 1

CHANGESET_BUNDLE_V1 = "changeset_bundle.v1"

KNOWN_DRAFT_CONTRACTS = frozenset({RECIPE_COOK_V2, CHANGESET_BUNDLE_V1})

AI_DRAFT_CONTRACTS_HEADER = "X-Culina-AI-Draft-Contracts"


class ClientContractUpgradeRequired(Exception):
    """Client cannot generate or continue with the required draft contract version."""

    code = "client_contract_upgrade_required"
    default_message = "当前应用版本不支持新的做菜确认，请刷新并更新后继续。原草稿仍会安全保留。"

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.default_message)
        self.message = message or self.default_message

    def to_detail(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


@dataclass(frozen=True, slots=True)
class DraftContractCapabilities:
    values: frozenset[str]

    @property
    def recipe_cook_versions(self) -> frozenset[str]:
        return frozenset(value for value in self.values if value in RECIPE_COOK_ACCEPTED_VERSIONS)

    @property
    def supports_changeset_bundle_v1(self) -> bool:
        return CHANGESET_BUNDLE_V1 in self.values


def parse_draft_contract_capabilities(raw: str | None) -> DraftContractCapabilities:
    values = frozenset(
        token.strip()
        for token in (raw or "").split(",")
        if token.strip() in KNOWN_DRAFT_CONTRACTS
    )
    return DraftContractCapabilities(values=values)


def select_recipe_cook_generation_version(
    capabilities: DraftContractCapabilities,
    *,
    generated_version: str,
) -> str:
    if generated_version != RECIPE_COOK_V2:
        raise ClientContractUpgradeRequired()
    if RECIPE_COOK_V2 in capabilities.recipe_cook_versions:
        return RECIPE_COOK_V2
    raise ClientContractUpgradeRequired()


def accepted_recipe_cook_versions() -> set[str]:
    return set(RECIPE_COOK_ACCEPTED_VERSIONS)


def generated_recipe_cook_version() -> str:
    return RECIPE_COOK_GENERATED_VERSION


def recipe_cook_contracts_probe() -> dict[str, object]:
    return {
        "accepted_versions": sorted(RECIPE_COOK_ACCEPTED_VERSIONS),
        "generated_version": RECIPE_COOK_GENERATED_VERSION,
        "projection_version": RECIPE_COOK_PROJECTION_VERSION,
    }


def require_recipe_cook_schema_version(payload: dict) -> str:
    schema_version = str(payload.get("schemaVersion") or payload.get("schema_version") or "").strip()
    if not schema_version:
        schema_version = RECIPE_COOK_GENERATED_VERSION
    if schema_version not in RECIPE_COOK_ACCEPTED_VERSIONS:
        raise ValueError(f"不支持的做菜草稿版本: {schema_version}")
    return schema_version


def default_draft_schema_version(draft_type: str, payload: dict | None = None) -> str:
    """Resolve canonical fallback schemaVersion for a draft_type when omitted."""
    data = payload if isinstance(payload, dict) else {}
    if draft_type == "recipe_cook":
        return RECIPE_COOK_GENERATED_VERSION
    if draft_type in {"inventory_intake", "inventory_operation", "family_memory"}:
        return f"{draft_type}.v1"
    if draft_type in {"shopping_list", "meal_plan", "meal_log"}:
        return f"{draft_type}_operation.v1"
    has_operations = isinstance(data.get("operations"), list) and len(data.get("operations") or []) > 0
    action = str(data.get("action") or "").strip()
    nested_payload = data.get("payload")
    has_nested_payload = isinstance(nested_payload, dict) and bool(nested_payload)
    if draft_type == "ingredient_profile":
        return (
            "ingredient_profile_operation.v1"
            if has_operations or action in {"update", "transition_tracking_mode"}
            else "ingredient_profile.v1"
        )
    if draft_type in {"food_profile", "recipe"}:
        is_op = (action and action != "create") or (action == "create" and has_nested_payload)
        return f"{draft_type}_operation.v1" if is_op else f"{draft_type}.v1"
    return f"{draft_type}.v1"
