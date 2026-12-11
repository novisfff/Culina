from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import math
from typing import Annotated, Literal, TypeAlias

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_serializer,
    field_validator,
    model_validator,
)

from app.core.enums import FamilyModelProviderStatus, ModelUsageMeter
from app.core.utils import format_decimal_fixed, format_decimal_fixed_optional
from app.services.family_model_settings.adapter_registry import (
    DASHSCOPE_REGION_ENDPOINTS,
    DashScopeRegion,
    derive_dashscope_websocket_url,
)
from app.services.family_model_settings.reasoning_profile import (
    DeepEffortValue,
    FastEffortValue,
    ReasoningProtocolFlavor,
    StandardEffortValue,
    reasoning_profile_target_fingerprint,
)


# Application defaults and input guard, not a claim about every provider model.
DEFAULT_LLM_OUTPUT_TOKENS = 32768
MAX_LLM_OUTPUT_TOKENS = 524288
DEFAULT_LLM_CONTEXT_WINDOW_TOKENS = 128000
MIN_LLM_CONTEXT_WINDOW_TOKENS = 4096
MAX_LLM_CONTEXT_WINDOW_TOKENS = 10_000_000
DEFAULT_RERANK_CANDIDATES = 50
DEFAULT_USD_TO_CNY_FX = Decimal("7.25")
_MAX_FX_RATES = 16


def _normalize_fx_rates_map(value: object) -> object:
    if value is None:
        return {}
    if not isinstance(value, dict):
        return value
    if len(value) > _MAX_FX_RATES:
        raise ValueError("family_model_fx_rates_too_many")
    normalized: dict[str, Decimal] = {}
    for raw_currency, raw_rate in value.items():
        if not isinstance(raw_currency, str):
            raise ValueError("family_model_fx_currency_invalid")
        currency = raw_currency.strip().upper()
        if not (3 <= len(currency) <= 8) or not currency.isalpha():
            raise ValueError("family_model_fx_currency_invalid")
        try:
            rate = Decimal(str(raw_rate))
        except Exception as exc:
            raise ValueError("family_model_fx_rate_invalid") from exc
        if not rate.is_finite() or rate <= 0:
            raise ValueError("family_model_fx_rate_invalid")
        normalized[currency] = rate
    return normalized


FamilyModelCapability = Literal[
    "llm",
    "image_generation",
    "stt",
    "tts",
    "embedding",
    "rerank",
]
FamilyModelAdapterKind = Literal[
    "openai_compatible_http",
    "dashscope",
]
FamilyModelAuthMode = Literal["api_key", "no_auth"]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProviderProfileScopeOptions(_StrictModel):
    """The complete, non-secret credential scope declared by current adapters.

    These fields intentionally live only on profile creation.  A credential's
    endpoint/workspace scope is immutable after the first secret is written;
    changing it requires a second profile so an old endpoint can never observe
    a new key.
    """

    workspace_id: str | None = Field(default=None, min_length=1, max_length=160)
    region: str | None = Field(default=None, min_length=1, max_length=80)
    project_id: str | None = Field(default=None, min_length=1, max_length=160)

    @field_validator("workspace_id", "region", "project_id", mode="before")
    @classmethod
    def _strip_optional_scope_value(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip() or None
        return value


class ProviderCredentialMetadataOut(BaseModel):
    configured: bool
    version_number: int | None = None
    updated_at: datetime | None = None


class ProviderProfileCreateRequest(_StrictModel):
    display_name: str = Field(min_length=1, max_length=160)
    adapter_kind: FamilyModelAdapterKind
    auth_mode: FamilyModelAuthMode = "api_key"
    dashscope_region: DashScopeRegion | None = None
    api_base_url: str | None = Field(default=None, max_length=2048)
    websocket_base_url: str | None = Field(default=None, max_length=2048)
    options: ProviderProfileScopeOptions = Field(default_factory=ProviderProfileScopeOptions)
    workspace_id: str | None = Field(default=None, min_length=1, max_length=160)
    region: str | None = Field(default=None, min_length=1, max_length=80)
    project_id: str | None = Field(default=None, min_length=1, max_length=160)
    api_key: SecretStr | None = Field(default=None, max_length=4096)
    idempotency_key: str = Field(min_length=8, max_length=160)

    @field_validator(
        "display_name",
        "api_base_url",
        "websocket_base_url",
        "workspace_id",
        "region",
        "project_id",
        "idempotency_key",
        mode="before",
    )
    @classmethod
    def _strip_required_strings(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _require_auth_material(self) -> ProviderProfileCreateRequest:
        if self.adapter_kind == "dashscope":
            self.auth_mode = "api_key"
            region = self.dashscope_region or "cn-beijing"
            if region == "custom":
                if not self.api_base_url:
                    raise ValueError("family_model_api_base_url_required")
                if not self.websocket_base_url:
                    self.websocket_base_url = derive_dashscope_websocket_url(
                        self.api_base_url
                    )
            else:
                preset_api, preset_ws = DASHSCOPE_REGION_ENDPOINTS[region]
                self.api_base_url = preset_api
                self.websocket_base_url = self.websocket_base_url or preset_ws
        elif not self.api_base_url:
            raise ValueError("family_model_api_base_url_required")
        direct_scope = {
            key: value
            for key, value in {
                "workspace_id": self.workspace_id,
                "region": self.region,
                "project_id": self.project_id,
            }.items()
            if value is not None
        }
        nested_scope = self.options.model_dump(exclude_none=True)
        if any(
            key in nested_scope and nested_scope[key] != value
            for key, value in direct_scope.items()
        ):
            raise ValueError("family_model_provider_scope_options_conflict")
        self.options = ProviderProfileScopeOptions.model_validate(
            nested_scope | direct_scope
        )
        key = self.api_key.get_secret_value().strip() if self.api_key is not None else ""
        if self.auth_mode == "api_key" and not key:
            raise ValueError("family_model_api_key_required")
        if self.auth_mode == "no_auth" and key:
            raise ValueError("family_model_api_key_not_allowed")
        return self


class ProviderProfilePatchRequest(_StrictModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=160)
    status: FamilyModelProviderStatus | None = None
    base_profile_version_number: int = Field(ge=1)
    idempotency_key: str = Field(min_length=8, max_length=160)

    @field_validator("display_name", "idempotency_key", mode="before")
    @classmethod
    def _strip_patch_strings(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _require_mutation(self) -> ProviderProfilePatchRequest:
        if self.display_name is None and self.status is None:
            raise ValueError("family_model_provider_patch_empty")
        return self


class DeleteProviderProfileRequest(_StrictModel):
    base_profile_version_number: int = Field(ge=1)
    confirmation_name: str = Field(min_length=1, max_length=160)
    idempotency_key: str = Field(min_length=8, max_length=160)

    @field_validator("confirmation_name", "idempotency_key", mode="before")
    @classmethod
    def _strip_delete_strings(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class ProviderProfileReferenceOut(BaseModel):
    type: str
    name: str
    description: str
    resource_id: str
    can_unbind: bool = True


class ProviderProfileDeletionCheckOut(BaseModel):
    can_delete: bool
    blocking_references: list[ProviderProfileReferenceOut] = Field(default_factory=list)


class ProviderProfileOut(BaseModel):
    id: str
    display_name: str
    adapter_kind: FamilyModelAdapterKind
    auth_mode: FamilyModelAuthMode
    api_base_url: str
    websocket_base_url: str | None = None
    options: ProviderProfileScopeOptions = Field(default_factory=ProviderProfileScopeOptions)
    status: FamilyModelProviderStatus
    archived: bool
    version_number: int
    profile_version_number: int
    credential: ProviderCredentialMetadataOut
    created_at: datetime
    updated_at: datetime


class RotateProviderProfileSecretRequest(_StrictModel):
    new_api_key: SecretStr = Field(min_length=1, max_length=4096)
    base_settings_version_number: int = Field(ge=1)
    idempotency_key: str = Field(min_length=8, max_length=160)


class RotateProviderProfileSecretOut(BaseModel):
    configured: bool
    secret_version_number: int
    updated_at: datetime


class ProviderConnectionCheckRequest(_StrictModel):
    idempotency_key: str = Field(min_length=8, max_length=160)


class ProviderConnectionCheckOut(BaseModel):
    status: Literal["reachable", "not_supported"]
    detail: str | None = None
    checked_at: datetime
    latency_ms: int | None = Field(default=None, ge=0)
    profile_version_number: int
    models: list[str] = Field(default_factory=list, max_length=200)


class LlmReasoningProfile(_StrictModel):
    target_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    supported: bool
    protocol_flavor: ReasoningProtocolFlavor
    fast_effort: FastEffortValue | None = None
    standard_effort: StandardEffortValue | None = None
    deep_effort: DeepEffortValue | None = None
    supports_summary: bool = False
    returns_reasoning_text: bool = False
    probed_at: datetime | None = None


class LlmBindingDraft(_StrictModel):
    capability: Literal["llm"]
    variant_key: Literal["primary", "fast"]
    enabled: bool
    provider_profile_id: str | None = None
    requested_model: str = Field(default="", max_length=160)
    billing_scheme_key: Literal["llm-split-v1"] = "llm-split-v1"
    context_window_tokens: int = Field(
        default=DEFAULT_LLM_CONTEXT_WINDOW_TOKENS,
        ge=MIN_LLM_CONTEXT_WINDOW_TOKENS,
        le=MAX_LLM_CONTEXT_WINDOW_TOKENS,
    )
    max_input_tokens: int | None = Field(
        default=None,
        ge=1024,
        le=MAX_LLM_CONTEXT_WINDOW_TOKENS,
    )
    max_output_tokens: int | None = Field(default=None, ge=1, le=MAX_LLM_OUTPUT_TOKENS)
    supports_vision: bool = False
    supports_reasoning_effort: bool = False
    reasoning_profile: LlmReasoningProfile | None = None
    prompt_cache_enabled: bool = True
    supports_streaming: bool = True
    runtime_protocol: Literal["chat_completions", "responses"] = "chat_completions"

    @model_validator(mode="after")
    def _validate_limits_and_reasoning_profile(self) -> LlmBindingDraft:
        if (
            self.max_input_tokens is not None
            and self.max_input_tokens > self.context_window_tokens
        ):
            raise ValueError("family_model_max_input_exceeds_context")
        if not self.supports_reasoning_effort:
            self.reasoning_profile = None
            return self
        if self.reasoning_profile is not None:
            expected = reasoning_profile_target_fingerprint(
                provider_profile_id=self.provider_profile_id,
                requested_model=self.requested_model,
                runtime_protocol=self.runtime_protocol,
                supports_reasoning_effort=self.supports_reasoning_effort,
            )
            if self.reasoning_profile.target_fingerprint != expected:
                self.reasoning_profile = None
        return self


class ImageGenerationBindingDraft(_StrictModel):
    capability: Literal["image_generation"]
    variant_key: Literal["text", "reference"]
    enabled: bool
    provider_profile_id: str | None = None
    requested_model: str = Field(default="", max_length=160)
    billing_scheme_key: Literal["image-count-v1"] = "image-count-v1"
    openai_image_api_style: Literal["auto", "gpt_image", "legacy_openai"] = "auto"

    @model_validator(mode="before")
    @classmethod
    def _drop_legacy_unused_fields(cls, value: object) -> object:
        if isinstance(value, dict) and (
            "image_size" in value or "response_format" in value
        ):
            cleaned = dict(value)
            cleaned.pop("image_size", None)
            cleaned.pop("response_format", None)
            return cleaned
        return value


class SttBindingDraft(_StrictModel):
    capability: Literal["stt"]
    variant_key: Literal["default"] = "default"
    enabled: bool
    provider_profile_id: str | None = None
    requested_model: str = Field(default="", max_length=160)
    billing_scheme_key: Literal["stt-seconds-v1"] = "stt-seconds-v1"
    language_hint: str | None = Field(default=None, max_length=32)
    hotwords: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("language_hint", mode="before")
    @classmethod
    def _strip_language_hint(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip() or None
        return value

    @field_validator("hotwords")
    @classmethod
    def _validate_hotwords(cls, values: list[str]) -> list[str]:
        normalized = [value.strip() for value in values]
        if any(not value or len(value) > 80 for value in normalized):
            raise ValueError("family_model_hotword_invalid")
        if len(set(normalized)) != len(normalized):
            raise ValueError("family_model_hotword_duplicate")
        return normalized


class TtsBindingDraft(_StrictModel):
    capability: Literal["tts"]
    variant_key: Literal["default"] = "default"
    enabled: bool
    provider_profile_id: str | None = None
    requested_model: str = Field(default="", max_length=160)
    billing_scheme_key: Literal["tts-characters-v1"] = "tts-characters-v1"
    voice: str | None = Field(default=None, max_length=80)
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    output_format: Literal["mp3", "opus", "wav", "flac"] = "mp3"

    @field_validator("speed", mode="before")
    @classmethod
    def _validate_speed(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("family_model_tts_speed_invalid")
        if isinstance(value, (int, float)):
            if not math.isfinite(float(value)):
                raise ValueError("family_model_tts_speed_invalid")
            return round(float(value), 2)
        return value


class EmbeddingBindingDraft(_StrictModel):
    capability: Literal["embedding"]
    variant_key: Literal["search"] = "search"
    enabled: bool
    provider_profile_id: str | None = None
    requested_model: str = Field(default="", max_length=160)
    billing_scheme_key: Literal["embedding-token-v1"] = "embedding-token-v1"
    dimensions: int = Field(ge=1, le=65536)
    send_dimensions: bool = True


class RerankBindingDraft(_StrictModel):
    capability: Literal["rerank"]
    variant_key: Literal["search"] = "search"
    enabled: bool
    provider_profile_id: str | None = None
    requested_model: str = Field(default="", max_length=160)
    billing_scheme_key: Literal["rerank-token-v1", "rerank-request-v1"] = "rerank-token-v1"
    top_n: int = Field(default=DEFAULT_RERANK_CANDIDATES, ge=1, le=200)
    rerank_endpoint_path: Literal["/rerank", "/reranks"] = "/rerank"

    @model_validator(mode="before")
    @classmethod
    def _drop_legacy_instruction(cls, value: object) -> object:
        if isinstance(value, dict) and "instruction" in value:
            cleaned = dict(value)
            cleaned.pop("instruction", None)
            return cleaned
        return value


FamilyModelBindingDraft: TypeAlias = Annotated[
    LlmBindingDraft
    | ImageGenerationBindingDraft
    | SttBindingDraft
    | TtsBindingDraft
    | EmbeddingBindingDraft
    | RerankBindingDraft,
    Field(discriminator="capability"),
]


class FamilyModelPriceRateRequest(_StrictModel):
    capability: FamilyModelCapability
    variant_key: str = Field(min_length=1, max_length=120)
    meter: ModelUsageMeter
    unit_quantity: Decimal = Field(gt=0, max_digits=30, decimal_places=6)
    unit_price: Decimal | None = Field(default=None, ge=0, max_digits=30, decimal_places=12)
    source_currency: str = Field(min_length=3, max_length=8)
    fx_to_cny: Decimal | None = Field(default=None, gt=0, max_digits=30, decimal_places=12)
    reported_model_aliases: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("source_currency", mode="before")
    @classmethod
    def _normalize_currency(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("reported_model_aliases")
    @classmethod
    def _normalize_aliases(cls, values: list[str]) -> list[str]:
        normalized = [value.strip() for value in values]
        if any(not value or len(value) > 160 for value in normalized):
            raise ValueError("family_model_reported_model_alias_invalid")
        if len(set(normalized)) != len(normalized):
            raise ValueError("family_model_reported_model_alias_duplicate")
        return normalized

    @field_serializer("unit_quantity", "unit_price", "fx_to_cny", when_used="json")
    def _serialize_decimal_fields(self, value: Decimal | None) -> str | None:
        return format_decimal_fixed_optional(value)

    @model_validator(mode="after")
    def _validate_price_and_currency_defaults(self) -> FamilyModelPriceRateRequest:
        if self.unit_price is None and not (
            self.capability == "llm"
            and self.meter is ModelUsageMeter.CACHED_INPUT_TOKENS
        ):
            raise ValueError("family_model_price_required")
        if self.source_currency == "CNY" and self.fx_to_cny is None:
            self.fx_to_cny = Decimal("1")
        return self


class FamilyModelPriceDraftPayload(_StrictModel):
    """A non-secret price-only draft kept beside, not inside, config edits."""

    base_price_version_id: str | None = None
    rates: list[FamilyModelPriceRateRequest] = Field(default_factory=list, max_length=256)
    fx_rates: dict[str, Decimal] = Field(default_factory=dict)
    change_note: str = Field(default="", max_length=255)

    @field_validator("fx_rates", mode="before")
    @classmethod
    def _validate_fx_rates(cls, value: object) -> object:
        return _normalize_fx_rates_map(value)

    @field_serializer("fx_rates", when_used="json")
    def _serialize_fx_rates(self, value: dict[str, Decimal]) -> dict[str, str]:
        return {currency: format_decimal_fixed(rate) for currency, rate in value.items()}

    @model_validator(mode="after")
    def _validate_unique_rate_identities(self) -> FamilyModelPriceDraftPayload:
        identities = [
            (rate.capability, rate.variant_key, rate.meter.value)
            for rate in self.rates
        ]
        if len(identities) != len(set(identities)):
            raise ValueError("family_model_duplicate_price_rate")
        return self


class FamilyModelConfigDraftPayload(_StrictModel):
    base_config_revision_id: str | None = None
    search_profile_id: str | None = None
    bindings: list[FamilyModelBindingDraft] = Field(default_factory=list, max_length=16)
    price_rates: list[FamilyModelPriceRateRequest] = Field(default_factory=list, max_length=256)
    fx_rates: dict[str, Decimal] = Field(default_factory=dict)
    price_draft: FamilyModelPriceDraftPayload | None = None
    change_note: str = Field(default="", max_length=255)

    @field_validator("fx_rates", mode="before")
    @classmethod
    def _validate_fx_rates(cls, value: object) -> object:
        return _normalize_fx_rates_map(value)

    @field_serializer("fx_rates", when_used="json")
    def _serialize_fx_rates(self, value: dict[str, Decimal]) -> dict[str, str]:
        return {currency: format_decimal_fixed(rate) for currency, rate in value.items()}

    @model_validator(mode="after")
    def _validate_unique_identities(self) -> FamilyModelConfigDraftPayload:
        binding_identities = [
            (binding.capability, binding.variant_key) for binding in self.bindings
        ]
        if len(binding_identities) != len(set(binding_identities)):
            raise ValueError("family_model_duplicate_capability_binding")
        rate_identities = [
            (rate.capability, rate.variant_key, rate.meter.value)
            for rate in self.price_rates
        ]
        if len(rate_identities) != len(set(rate_identities)):
            raise ValueError("family_model_duplicate_price_rate")
        return self


class SaveConfigDraftRequest(FamilyModelConfigDraftPayload):
    base_draft_version_number: int = Field(ge=0)
    idempotency_key: str = Field(min_length=8, max_length=160)
    # A first vector identity creates an immutable search profile. Keep this
    # acknowledgement write-only so it can never be replayed as draft state.
    confirm_initial_search_index: bool = False

    def storage_payload(self) -> FamilyModelConfigDraftPayload:
        return FamilyModelConfigDraftPayload.model_validate(
            self.model_dump(
                mode="json",
                exclude={
                    "base_draft_version_number",
                    "idempotency_key",
                    "confirm_initial_search_index",
                },
            )
        )


class FamilyModelConfigDraftOut(BaseModel):
    base_config_revision_id: str | None = None
    draft_version_number: int
    payload: FamilyModelConfigDraftPayload
    validation_status: str
    validation_errors: list[dict[str, str]] = Field(default_factory=list)
    updated_at: datetime | None = None


class ValidateDraftRequest(_StrictModel):
    base_draft_version_number: int = Field(ge=0)


class FamilyModelDraftValidationIssueOut(BaseModel):
    code: str
    field: str | None = None


class FamilyModelDraftValidationOut(BaseModel):
    valid: bool
    draft_version_number: int
    errors: list[FamilyModelDraftValidationIssueOut] = Field(default_factory=list)
    config_checksum: str | None = None
    price_checksum: str | None = None


class PublishFamilyModelSettingsRequest(_StrictModel):
    base_settings_version_number: int = Field(ge=1)
    base_draft_version_number: int = Field(ge=1)
    idempotency_key: str = Field(min_length=8, max_length=160)
    config_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    price_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    current_password: SecretStr | None = Field(default=None, min_length=1, max_length=1024)

    @field_validator("idempotency_key", "config_checksum", "price_checksum", mode="before")
    @classmethod
    def _strip_publish_strings(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class PublishedFamilyModelConfigurationOut(BaseModel):
    config_revision_id: str
    price_version_id: str
    settings_version_number: int
    config_checksum: str
    price_checksum: str
    search_profile_id: str | None = None


class _SearchReplacementInput(_StrictModel):
    """Owner input for an immutable Embedding replacement preview/create."""

    base_settings_version_number: int = Field(ge=1)
    base_search_profile_id: str = Field(min_length=1, max_length=64)
    provider_profile_id: str = Field(min_length=1, max_length=64)
    requested_model: str = Field(min_length=1, max_length=160)
    dimensions: int = Field(ge=1, le=65536)
    rates: list[FamilyModelPriceRateRequest] = Field(min_length=1, max_length=8)

    @field_validator(
        "base_search_profile_id", "provider_profile_id", "requested_model", mode="before"
    )
    @classmethod
    def _strip_search_replacement_strings(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _validate_embedding_only_rates(self) -> _SearchReplacementInput:
        identities = [(rate.capability, rate.variant_key, rate.meter.value) for rate in self.rates]
        if len(identities) != len(set(identities)):
            raise ValueError("family_model_duplicate_price_rate")
        if any(
            rate.capability != "embedding" or rate.variant_key != "search"
            for rate in self.rates
        ):
            raise ValueError("family_search_replacement_price_invalid")
        return self


class SearchReplacementPreviewRequest(_SearchReplacementInput):
    pass


class CreateSearchReplacementRequest(_SearchReplacementInput):
    confirm_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    current_password: SecretStr = Field(min_length=1, max_length=1024)
    idempotency_key: str = Field(min_length=8, max_length=160)

    @field_validator("confirm_checksum", "idempotency_key", mode="before")
    @classmethod
    def _strip_search_replacement_confirmation(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class SearchReplacementMutationRequest(_StrictModel):
    base_settings_version_number: int = Field(ge=1)
    idempotency_key: str = Field(min_length=8, max_length=160)

    @field_validator("idempotency_key", mode="before")
    @classmethod
    def _strip_search_replacement_mutation_key(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class CapabilityTestRequest(_StrictModel):
    variant_key: str = Field(min_length=1, max_length=120)
    confirm_billable: bool = False
    base_draft_version_number: int | None = Field(default=None, ge=0)
    provider_profile_id: str | None = Field(default=None, min_length=1, max_length=120)
    requested_model: str | None = Field(default=None, min_length=1, max_length=160)
    dimensions: int | None = Field(default=None, ge=1, le=65536)
    send_dimensions: bool | None = None
    idempotency_key: str = Field(min_length=8, max_length=160)

    @field_validator(
        "variant_key",
        "provider_profile_id",
        "requested_model",
        "idempotency_key",
        mode="before",
    )
    @classmethod
    def _strip_capability_test_strings(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class CapabilityTestOut(BaseModel):
    audio_preview_data_url: str | None = None
    capability: FamilyModelCapability
    variant_key: str
    status: Literal["succeeded", "failed", "blocked"]
    detail: str
    checked_at: datetime
    detected_reasoning_profile: LlmReasoningProfile | None = None
    detected_embedding_dimensions: int | None = None
    updated_draft_version_number: int | None = None


class SearchReplacementPreviewOut(BaseModel):
    document_count: int
    minimum_estimated_tokens: int
    conservative_estimated_tokens: int
    minimum_estimated_cost_cny: Decimal
    conservative_estimated_cost_cny: Decimal
    confirmation_checksum: str

    @field_serializer("minimum_estimated_cost_cny", "conservative_estimated_cost_cny", when_used="json")
    def _serialize_estimated_costs(self, value: Decimal) -> str:
        return format_decimal_fixed(value)


class SearchReplacementFailureOut(BaseModel):
    code: str
    detail: str
    provider_http_status: int | None = Field(default=None, ge=100, le=599)
    provider_error_code: str | None = None
    provider_error_message: str | None = None
    request_sent: bool | None = None
    execution_certainty: Literal["confirmed_executed", "confirmed_not_executed", "unknown"] | None = None


class SearchReplacementOut(BaseModel):
    profile_id: str
    status: Literal["provisioning", "failed", "active", "cancelled", "superseded", "retired"]
    total_documents: int
    indexed_documents: int
    failed_documents: int
    budget_blocked_documents: int
    retryable: bool
    created_at: datetime
    activated_at: datetime | None = None
    failure: SearchReplacementFailureOut | None = None


class SaveFamilyModelPricesDraftRequest(FamilyModelPriceDraftPayload):
    base_draft_version_number: int = Field(ge=0)
    idempotency_key: str = Field(min_length=8, max_length=160)

    @field_validator("idempotency_key", "change_note", mode="before")
    @classmethod
    def _strip_price_draft_strings(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class FamilyModelPriceRateOut(BaseModel):
    capability: FamilyModelCapability
    variant_key: str
    meter: ModelUsageMeter
    provider_profile_id: str
    billing_model: str
    billing_scheme_key: str
    unit_quantity: Decimal
    unit_price: Decimal | None = None
    source_currency: str
    fx_to_cny: Decimal
    unit_price_cny: Decimal | None = None
    reported_model_aliases: list[str] = Field(default_factory=list)

    @field_serializer("unit_quantity", "unit_price", "fx_to_cny", "unit_price_cny", when_used="json")
    def _serialize_decimal_fields(self, value: Decimal | None) -> str | None:
        return format_decimal_fixed_optional(value)


class FamilyModelPricesDraftOut(BaseModel):
    base_price_version_id: str | None = None
    draft_version_number: int
    rates: list[FamilyModelPriceRateRequest] = Field(default_factory=list)
    fx_rates: dict[str, Decimal] = Field(default_factory=dict)
    change_note: str = ""
    updated_at: datetime | None = None

    @field_serializer("fx_rates", when_used="json")
    def _serialize_fx_rates(self, value: dict[str, Decimal]) -> dict[str, str]:
        return {currency: format_decimal_fixed(rate) for currency, rate in value.items()}


class FamilyModelPriceVersionSummaryOut(BaseModel):
    id: str
    config_revision_id: str | None = None
    search_profile_id: str | None = None
    base_price_version_id: str | None = None
    purpose: str
    version_number: int
    checksum: str
    change_note: str
    published_by: str | None = None
    published_at: datetime


class FamilyModelPricesOut(BaseModel):
    active_config_revision_id: str | None = None
    active_price_version_id: str | None = None
    current_rates: list[FamilyModelPriceRateOut] = Field(default_factory=list)
    fx_rates: dict[str, Decimal] = Field(default_factory=dict)
    history: list[FamilyModelPriceVersionSummaryOut] = Field(default_factory=list)
    draft: FamilyModelPricesDraftOut | None = None

    @field_serializer("fx_rates", when_used="json")
    def _serialize_fx_rates(self, value: dict[str, Decimal]) -> dict[str, str]:
        return {currency: format_decimal_fixed(rate) for currency, rate in value.items()}


class PublishFamilyModelPricesRequest(_StrictModel):
    base_settings_version_number: int = Field(ge=1)
    base_price_version_id: str = Field(min_length=1, max_length=64)
    idempotency_key: str = Field(min_length=8, max_length=160)
    confirm_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    change_note: str = Field(min_length=1, max_length=255)
    rates: list[FamilyModelPriceRateRequest] = Field(min_length=1, max_length=256)
    fx_rates: dict[str, Decimal] = Field(default_factory=dict)

    @field_validator("fx_rates", mode="before")
    @classmethod
    def _validate_publish_fx_rates(cls, value: object) -> object:
        return _normalize_fx_rates_map(value)

    @field_serializer("fx_rates", when_used="json")
    def _serialize_fx_rates(self, value: dict[str, Decimal]) -> dict[str, str]:
        return {currency: format_decimal_fixed(rate) for currency, rate in value.items()}

    @field_validator("idempotency_key", "confirm_checksum", "change_note", mode="before")
    @classmethod
    def _strip_price_publish_strings(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _validate_unique_rate_identities(self) -> PublishFamilyModelPricesRequest:
        identities = [
            (rate.capability, rate.variant_key, rate.meter.value)
            for rate in self.rates
        ]
        if len(identities) != len(set(identities)):
            raise ValueError("family_model_duplicate_price_rate")
        return self


class PublishedFamilyModelPricesOut(BaseModel):
    config_revision_id: str
    price_version_id: str
    settings_version_number: int
    price_checksum: str


class FamilyModelSettingsOut(BaseModel):
    version_number: int
    active_config_revision_id: str | None = None
    active_price_version_id: str | None = None
    active_search_profile_id: str | None = None
    provider_profiles: list[ProviderProfileOut] = Field(default_factory=list)
    updated_at: datetime
