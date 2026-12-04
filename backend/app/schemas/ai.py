from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.enums import AiMode, AIConversationVisibility, Difficulty
from app.schemas.ai_auto_execution import AIOperationResultProjectionOut
from app.services.ai_auto_execution.policy_types import AICacheScope
from app.schemas.media import MediaAssetOut
from app.schemas.recipes import RecipeIngredientIn, RecipeStepIn


class AIConversationOut(BaseModel):
    id: str
    family_id: str
    owner_user_id: str
    owner_display_name: str
    visibility: AIConversationVisibility
    is_owner: bool
    mode: AiMode
    prompt: str
    response: str
    created_at: datetime
    created_by: str | None = None
    context: dict
    title: str = ""
    summary: str = ""
    status: str = "active"
    last_message_at: datetime | None = None
    last_run_status: str = ""


class AIConversationVisibilityRequest(BaseModel):
    visibility: AIConversationVisibility


AiThinkingTier = Literal["fast", "standard", "deep"]


class AIConversationThinkingTierRequest(BaseModel):
    thinking_tier: AiThinkingTier


class AIRecommendationOut(BaseModel):
    id: str
    family_id: str
    title: str
    detail: str
    created_at: datetime


class RecipeCookContractsProbe(BaseModel):
    accepted_versions: list[str] = Field(default_factory=list)
    generated_version: str
    projection_version: int


class AIStatusResponse(BaseModel):
    configured: bool
    enabled: bool
    supports_vision: bool = False
    available_thinking_tiers: list[AiThinkingTier] = Field(default_factory=list)
    default_thinking_tier: AiThinkingTier = "standard"
    supports_reasoning_preview: bool = False
    status: Literal["ready", "not_configured", "disabled", "degraded"]
    detail: str
    capabilities: dict[
        Literal[
            "llm",
            "image_generation",
            "stt",
            "tts",
            "realtime_audio",
            "embedding",
            "rerank",
        ],
        Literal["available", "unavailable", "provisioning", "failed", "budget_blocked"],
    ]
    usage_mode: Literal["off", "simple"] = "simple"
    recipe_cook_contracts: RecipeCookContractsProbe | None = None


class AIRecipeDraftOut(BaseModel):
    title: str
    servings: int
    prep_minutes: int
    difficulty: Difficulty
    ingredient_items: list[RecipeIngredientIn]
    steps: list[RecipeStepIn]
    tips: str = ""
    scene_tags: list[str] = Field(default_factory=list)
    media_ids: list[str] = Field(default_factory=list)


class GenerateRecipeDraftRequest(BaseModel):
    title: str = ""
    prompt: str = ""
    ingredient_ids: list[str] = Field(default_factory=list)
    extra_ingredients: list[str] = Field(default_factory=list)
    servings: int | None = None
    prep_minutes: int | None = None
    difficulty: Difficulty | None = None
    scene_tags: list[str] = Field(default_factory=list)
    generate_image: bool = True


class GenerateRecipeDraftResponse(BaseModel):
    draft: AIRecipeDraftOut | None = None
    agent_run_id: str
    status: Literal["completed", "failed"]
    error: str | None = None
    image_render_payload: dict | None = None


AIMessageRole = Literal["user", "assistant", "system"]
AIMessagePartType = Literal[
    "text",
    "reasoning",
    "image",
    "result_card",
    "draft",
    "approval_request",
    "human_input_request",
    "error_recovery",
    "run_activity",
    "plan_progress",
]
AIResultCardType = Literal[
    "today_recommendation",
    "recipe_draft",
    "approval_request",
    "error_recovery",
    "inventory_summary",
    "operation_result",
    "meal_plan_draft",
    "shopping_list_draft",
    "meal_log_draft",
    "food_profile_draft",
    "ui_actions",
    "recipe_shortage",
    "meal_idea_proposal",
]
AIRunEventStatus = Literal["pending", "running", "waiting", "completed", "failed", "cancelled"]
AITaskDraftType = Literal[
    "recipe",
    "recipe_cook",
    "ingredient_profile",
    "shopping_list",
    "inventory_intake",
    "meal_plan",
    "meal_log",
    "food_profile",
    "inventory_operation",
    "family_memory",
]
AITaskDraftStatus = Literal[
    "pending_confirmation",
    "executed",
    "no_change",
    "rejected",
    "expired",
    "execution_failed",
    "pending_retry",
    "reverted",
    "cancelled",
]
AIApprovalStatus = Literal["pending", "approved", "rejected", "cancelled", "expired"]
AIApprovalDecision = Literal["approved", "rejected"]


class AIMealIdeaSubjectDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schemaVersion: Literal["meal_idea_subject.v1"]
    title: str = Field(min_length=1, max_length=120)
    ingredientIds: list[str] = Field(min_length=1, max_length=30)
    reason: str = Field(min_length=1, max_length=500)
    preparationSummary: str | None = Field(default=None, max_length=500)


class AISubjectIn(BaseModel):
    model_config = ConfigDict(extra="allow")

    source: str | None = Field(default=None, max_length=80)
    recipe_id: str | None = Field(default=None, max_length=64)
    food_id: str | None = Field(default=None, max_length=64)
    ingredient_ids: list[str] = Field(default_factory=list, max_length=50)
    date_range: dict | None = None
    extra: dict = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def normalize_reference_keys(cls, value):
        if not isinstance(value, dict):
            return value
        normalized = dict(value)
        aliases = {
            "recipeId": "recipe_id",
            "foodId": "food_id",
            "ingredientIds": "ingredient_ids",
            "dateRange": "date_range",
        }
        for source, target in aliases.items():
            if source in normalized and target not in normalized:
                normalized[target] = normalized[source]
        return normalized

    @model_validator(mode="after")
    def validate_product_loop_subject(self) -> "AISubjectIn":
        if self.source == "meal_idea_proposal":
            meal_idea = AIMealIdeaSubjectDTO.model_validate(self.extra.get("mealIdea"), strict=True)
            if self.ingredient_ids != meal_idea.ingredientIds:
                raise ValueError("meal idea ingredient_ids must match")
            self.extra = {**self.extra, "mealIdea": meal_idea.model_dump(mode="json")}
        elif self.source == "inventory_intake_candidates":
            raise ValueError("inventory_intake_candidates 已下线，请改用 inventory_intake 正式草稿")
        return self


class AIChatAttachmentIn(BaseModel):
    type: Literal["image"] = "image"
    media_id: str = Field(max_length=64)
    client_attachment_id: str | None = Field(default=None, max_length=120)

    @model_validator(mode="before")
    @classmethod
    def normalize_attachment_keys(cls, value):
        if not isinstance(value, dict):
            return value
        normalized = dict(value)
        if "mediaId" in normalized and "media_id" not in normalized:
            normalized["media_id"] = normalized["mediaId"]
        if "clientAttachmentId" in normalized and "client_attachment_id" not in normalized:
            normalized["client_attachment_id"] = normalized["clientAttachmentId"]
        return normalized


class AIChatRequest(BaseModel):
    message: str = Field(default="", max_length=2000)
    conversation_id: str | None = Field(default=None, max_length=64)
    client_message_id: str | None = Field(default=None, max_length=120)
    client_run_id: str | None = Field(default=None, max_length=64)
    quick_task: str | None = Field(default=None, max_length=80)
    subject: AISubjectIn | None = None
    attachments: list[AIChatAttachmentIn] = Field(default_factory=list, max_length=6)
    thinking_tier: AiThinkingTier | None = None
    persist_history: bool = True

    @model_validator(mode="after")
    def validate_message_text(self) -> "AIChatRequest":
        if not self.message.strip() and not self.attachments:
            raise ValueError("消息不能为空")
        if not self.persist_history and self.quick_task != "cooking_assistant":
            raise ValueError("只有做菜页面助手支持不保存系统 AI 历史")
        if not self.persist_history and self.conversation_id:
            raise ValueError("不保存系统 AI 历史时不能续接系统 AI 会话")
        return self


class AIInventoryResultItemDTO(BaseModel):
    id: str
    sourceType: Literal["ingredient", "food"]
    ingredientId: str | None
    foodId: str | None
    inventoryItemId: str | None
    name: str
    image: dict | None = None
    quantity: str
    unit: str
    quantityTrackingMode: Literal["track_quantity", "not_track_quantity"]
    status: str
    displayStatus: Literal["available", "low_stock", "expiring", "expired"]
    expiryDate: str | None = None
    daysUntilExpiry: int | None = None
    lowStockThreshold: str | None = None
    purchaseDate: str = ""
    storageLocation: str | None = None
    suggestedAction: Literal["restock", "consume", "dispose"] | None = None


class AIInventorySummaryCardDataDTO(BaseModel):
    queryFocus: Literal["overview", "available", "expiring", "expired", "low_stock"]
    availableCount: int = Field(ge=0)
    expiringCount: int = Field(ge=0)
    expiredCount: int = Field(ge=0)
    lowStockCount: int = Field(ge=0)
    foodStockCount: int = Field(ge=0)
    items: list[AIInventoryResultItemDTO] = Field(default_factory=list)


class AITodayRecommendationItemDTO(BaseModel):
    entityType: Literal["food", "recipe"]
    entityId: str
    foodId: str | None = None
    recipeId: str | None = None
    name: str
    image: dict | None = None
    category: str | None = None
    foodType: str | None = None
    prepMinutes: int | None = None
    servings: int | None = None
    difficulty: str | None = None
    reason: str
    evidence: list[dict] = Field(default_factory=list)
    planSelection: dict | None = None


class AITodayRecommendationContextDTO(BaseModel):
    inventoryCount: int = Field(ge=0)
    expiringCount: int = Field(ge=0)
    recentMealCount: int = Field(ge=0)
    recipeCount: int = Field(ge=0)


class AITodayRecommendationCardDataDTO(BaseModel):
    recommendations: list[AITodayRecommendationItemDTO] = Field(default_factory=list)
    targetDate: date | None = None
    mealType: Literal["breakfast", "lunch", "dinner", "snack"] | None = None
    contextSummary: AITodayRecommendationContextDTO


class AIOperationResultEntityDTO(BaseModel):
    id: str
    label: str
    entityType: str | None = None
    operation: str | None = None
    operationLabel: str | None = None
    updatedAt: str | None = None


class AIOperationResultCardDataDTO(BaseModel):
    actionSummary: str = Field(min_length=1)
    entityCount: int = Field(ge=0)
    entityCountLabel: str = Field(min_length=1)
    workspaceLabel: str = Field(min_length=1)
    workspaceHint: str = Field(min_length=1)
    entities: list[AIOperationResultEntityDTO] = Field(default_factory=list)
    draft_id: str | None = None
    operation_id: str | None = None
    changeset_id: str | None = None
    changesetId: str | None = None
    childOperations: list[dict] = Field(default_factory=list)
    result_status: Literal["completed", "no_change", "failed", "reverted"] | None = None
    execution_mode: Literal["manual_approval", "policy_auto", "policy_no_change"] | None = None
    operation_status: Literal["pending", "completed", "failed", "reverted"] | None = None
    execution_explanation: str | None = None
    revert_availability: Literal["available", "expired", "unsupported", "blocked", "reverted"] | None = None
    revertible_until: datetime | None = None
    revert_blocked_code: str | None = None
    server_now: datetime | None = None
    cache_scopes: list[AICacheScope] = Field(default_factory=list)


class AIUiActionDTO(BaseModel):
    type: str = Field(min_length=1)
    stepIndex: int | None = Field(default=None, ge=0, le=200)
    tab: Literal["step", "ingredients"] | None = None
    timerId: str | None = Field(default=None, min_length=1, max_length=120)
    seconds: int | None = Field(default=None, ge=1, le=21600)
    name: str | None = Field(default=None, min_length=1, max_length=40)


class AIUiActionsCardDataDTO(BaseModel):
    surface: Literal["recipe_cook_page"]
    recipeId: str = Field(min_length=1, max_length=64)
    cookSessionId: str = Field(min_length=1, max_length=160)
    sessionRevision: int = Field(ge=0)
    actions: list[AIUiActionDTO] = Field(min_length=1, max_length=4)
    requiresConfirmation: bool = False


class AIInventoryIntakeCandidateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ingredientId: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    quantityMode: Literal["track_quantity", "not_track_quantity"]
    quantity: str | None = Field(default=None, pattern=r"^[0-9]+(?:\.[0-9]+)?$")
    unit: str | None = Field(default=None, max_length=32)
    selected: bool
    warnings: list[str] = Field(default_factory=list, max_length=20)
    confidence: float | None = Field(default=None, ge=0, le=1)
    sourceLabel: str | None = Field(default=None, max_length=120)


class AIInventoryIntakeCandidatesCardDataDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AIInventoryIntakeCandidateDTO] = Field(min_length=1, max_length=30)
    unresolvedLabels: list[str] = Field(default_factory=list, max_length=30)


class AIMealIdeaIngredientDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ingredientId: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    quantityMode: Literal["track_quantity", "not_track_quantity"]
    availableQuantity: str | None = Field(default=None, pattern=r"^[0-9]+(?:\.[0-9]+)?$")
    unit: str | None = Field(default=None, max_length=32)
    available: bool


class AIMealIdeaProposalCardDataDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=1, max_length=500)
    ingredientIds: list[str] = Field(min_length=1, max_length=30)
    ingredients: list[AIMealIdeaIngredientDTO] = Field(min_length=1, max_length=30)
    preparationSummary: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_ingredient_identity(self) -> "AIMealIdeaProposalCardDataDTO":
        if self.ingredientIds != [item.ingredientId for item in self.ingredients]:
            raise ValueError("ingredientIds must match ingredient summaries")
        return self


class AIResultCardDTO(BaseModel):
    id: str
    type: AIResultCardType
    title: str
    data: dict

    @model_validator(mode="after")
    def validate_query_card_data(self) -> "AIResultCardDTO":
        if self.type == "inventory_summary":
            AIInventorySummaryCardDataDTO.model_validate(self.data)
        elif self.type == "today_recommendation":
            AITodayRecommendationCardDataDTO.model_validate(self.data)
        elif self.type == "operation_result":
            AIOperationResultCardDataDTO.model_validate(self.data)
        elif self.type == "ui_actions":
            AIUiActionsCardDataDTO.model_validate(self.data)
        elif self.type == "meal_idea_proposal":
            AIMealIdeaProposalCardDataDTO.model_validate(self.data)
        return self


class AIPublicOperationResultEntityDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    label: str
    entityType: str | None = None
    operation: str | None = None
    operationLabel: str | None = None
    updatedAt: str | None = None


class AIPublicOperationResultCardDataDTO(AIOperationResultProjectionOut):
    entities: list[AIPublicOperationResultEntityDTO] = Field(default_factory=list)
    actionSummary: str = Field(min_length=1)
    entityCount: int = Field(ge=0)
    entityCountLabel: str = Field(min_length=1)
    workspaceLabel: str = Field(min_length=1)
    workspaceHint: str = Field(min_length=1)
    approvalId: str | None = None
    operationId: str | None = None
    draftId: str
    errorCode: str | None = None
    recoveryHint: str | None = None


class AIPublicOperationResultCardDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    type: Literal["operation_result"]
    title: str
    data: AIPublicOperationResultCardDataDTO


class AIOperationResultArtifactDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    type: Literal["ai_operation_result"]
    kind: Literal["operation_result"]
    version: Literal[1]
    status: Literal["completed", "no_change", "failed", "reverted"]
    sourceDraftId: str
    sourceOperationId: str | None = None
    payload: AIPublicOperationResultCardDTO

    @model_validator(mode="after")
    def validate_stable_identity(self) -> "AIOperationResultArtifactDTO":
        if self.id != f"ai_operation_result:{self.sourceDraftId}":
            raise ValueError("operation result artifact id must be Draft-keyed")
        if self.payload.id != f"operation-result:{self.sourceDraftId}":
            raise ValueError("operation result card id must be Draft-keyed")
        if self.payload.data.draft_id != self.sourceDraftId:
            raise ValueError("operation result payload draft id must match artifact")
        if self.payload.data.operation_id != self.sourceOperationId:
            raise ValueError("operation result operation id must match artifact")
        return self


class AIRecommendationSelectionRequest(BaseModel):
    part_id: str
    card_id: str
    entity_id: str
    food_plan_item_id: str


class AIInventoryQuickDraftRequest(BaseModel):
    part_id: str
    card_id: str
    item_id: str
    action: Literal["restock", "consume", "dispose"]


class AITaskDraftDTO(BaseModel):
    id: str
    conversation_id: str
    message_id: str | None = None
    run_id: str | None = None
    draft_type: AITaskDraftType
    payload: dict = Field(default_factory=dict)
    preview_summary: str
    status: AITaskDraftStatus | str
    version: int
    schema_version: str
    validation_errors: list[dict] = Field(default_factory=list)
    changeset_id: str | None = None
    changeset_seq: int | None = None
    temp_ref_key: str | None = None
    depends_on_refs: list[str] = Field(default_factory=list)
    dry_run_status: Literal["valid", "warning", "error"] | None = None
    dry_run_diagnostics: list[dict] = Field(default_factory=list)
    selected_for_commit: bool = True
    expires_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class AIApprovalFieldDTO(BaseModel):
    name: str
    label: str
    type: Literal["string", "number", "integer", "boolean", "array", "object"]
    widget: Literal[
        "input",
        "textarea",
        "switch",
        "select",
        "radio",
        "checkbox_group",
        "tag_selector",
        "date",
        "time",
        "recipe_draft_editor",
        "inventory_intake_editor",
        "changeset_bundle_editor",
    ]
    options: list[str | dict] | None = None
    allow_custom: bool = False
    placeholder: str | None = None
    required: bool = False


class AIApprovalRequestDTO(BaseModel):
    id: str
    conversation_id: str
    message_id: str | None = None
    run_id: str | None = None
    draft_id: str | None = None
    draft_version: int | None = None
    draft_schema_version: str | None = None
    changeset_id: str | None = None
    changeset_version: int | None = None
    approval_type: str
    status: AIApprovalStatus | str
    title: str
    instruction: str
    approve_label: str
    reject_label: str
    require_reject_comment: bool
    failure_summary: dict | None = None
    field_schema: list[AIApprovalFieldDTO]
    initial_values: dict = Field(default_factory=dict)
    submitted_values: dict = Field(default_factory=dict)
    decision: AIApprovalDecision | None = None
    comment: str | None = None
    resolved_at: datetime | None = None
    expires_at: datetime | None = None
    created_at: datetime


class AIHumanInputOptionDTO(BaseModel):
    id: str
    label: str
    description: str | None = None


class AIHumanInputRequestDTO(BaseModel):
    id: str
    question: str
    inputMode: Literal["choice", "text", "choice_or_text"]
    options: list[AIHumanInputOptionDTO] = Field(default_factory=list)
    allowMultiple: bool = False
    required: bool = True
    reason: str | None = None
    sourceSkills: list[str] = Field(default_factory=list)
    resumeHint: dict = Field(default_factory=dict)


class AIHumanInputResponseDTO(BaseModel):
    selectedOptionIds: list[str] = Field(default_factory=list)
    text: str = ""
    summary: str = ""


class AIMessageImageDTO(BaseModel):
    media_id: str
    asset: MediaAssetOut
    alt: str = ""


class AIPlanProgressStepDTO(BaseModel):
    id: str
    label: str
    status: Literal["pending", "in_progress", "completed", "skipped"]
    detail: str | None = None


class AIPlanProgressDTO(BaseModel):
    title: str = ""
    steps: list[AIPlanProgressStepDTO] = Field(default_factory=list)
    completedCount: int = 0
    totalCount: int = 0
    updatedAt: str | None = None


class AIMessagePartDTO(BaseModel):
    id: str
    type: AIMessagePartType
    status: str | None = None
    responded_at: datetime | None = None
    text: str | None = None
    duration_ms: int | None = None
    image: AIMessageImageDTO | None = None
    card: AIResultCardDTO | None = None
    draft: AITaskDraftDTO | None = None
    approval: AIApprovalRequestDTO | None = None
    request: AIHumanInputRequestDTO | None = None
    response: AIHumanInputResponseDTO | None = None
    activity: AIRunEventDTO | None = None
    plan: AIPlanProgressDTO | None = None


class AIMessageDTO(BaseModel):
    id: str
    conversation_id: str
    role: AIMessageRole
    content: str
    content_type: str
    parts: list[AIMessagePartDTO]
    run_id: str | None = None
    status: str
    metadata: dict = Field(default_factory=dict)
    client_message_id: str | None = None
    created_at: datetime
    timeline_position: int = 0
    snapshot_sequence: int = 0


class AITimelineEventDTO(BaseModel):
    event_id: str
    conversation_id: str
    run_id: str | None = None
    message_id: str | None = None
    sequence: int
    event_type: str
    operation: str
    part_id: str | None = None
    payload: dict = Field(default_factory=dict)
    is_terminal: bool = False


class AIConversationSnapshotDTO(BaseModel):
    conversation_id: str
    snapshot_sequence: int
    messages: list[AIMessageDTO] = Field(default_factory=list)


class AIConversationReplayDTO(BaseModel):
    conversation_id: str
    from_sequence: int
    to_sequence: int
    events: list[AITimelineEventDTO] = Field(default_factory=list)


class AIRunDTO(BaseModel):
    id: str
    agent_key: str
    intent: str
    status: str
    model: str = ""
    fallback_used: bool = False
    fallback_reason_code: str | None = None
    created_at: datetime


class AIRunEventDTO(BaseModel):
    id: str
    run_id: str
    type: str
    internal_code: str
    user_message: str
    status: AIRunEventStatus
    payload: dict[str, Any] | None = None
    created_at: datetime


class AIRunCancellationRequestDTO(BaseModel):
    run_id: str
    status: Literal["requested", "applied"]
    outcome_code: str
    requested_at: datetime
    resolved_at: datetime | None = None


class AIRunCancellationResponse(BaseModel):
    outcome: Literal["cancel_requested", "cancelled", "already_cancelled"]
    request: AIRunCancellationRequestDTO
    run: AIRunDTO | None = None
    events: list[AIRunEventDTO] = Field(default_factory=list)


class AIRunRetryRequest(BaseModel):
    client_run_id: str | None = Field(default=None, max_length=64)
    thinking_tier: AiThinkingTier | None = None


class AIRunSteerRequest(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    client_message_id: str = Field(min_length=1, max_length=120)

    @model_validator(mode="before")
    @classmethod
    def normalize_steer_keys(cls, value):
        if not isinstance(value, dict):
            return value
        normalized = dict(value)
        if "clientMessageId" in normalized and "client_message_id" not in normalized:
            normalized["client_message_id"] = normalized["clientMessageId"]
        return normalized

    @model_validator(mode="after")
    def validate_non_empty_content(self) -> "AIRunSteerRequest":
        if not self.content.strip():
            raise ValueError("补充指令内容不能为空")
        if not self.client_message_id.strip():
            raise ValueError("client_message_id 不能为空")
        return self


class AIRunSteerDTO(BaseModel):
    id: str
    run_id: str
    conversation_id: str
    user_id: str
    client_message_id: str
    content: str
    status: Literal["queued", "consumed", "dropped"]
    consumed_at_step: int | None = None
    consumed_tape_seq: int | None = None
    timeline_message_id: str | None = None
    created_at: datetime


class AIRunSteerResponse(BaseModel):
    outcome: Literal["queued", "already_queued", "already_consumed", "already_dropped"]
    steer: AIRunSteerDTO
    run: AIRunDTO


class AIRunTraceSpanDTO(BaseModel):
    id: str
    runId: str
    conversationId: str | None = None
    traceId: str
    spanId: str
    parentSpanId: str | None = None
    spanType: str
    name: str
    status: str
    roundIndex: int | None = None
    attemptIndex: int | None = None
    startedAt: datetime
    endedAt: datetime | None = None
    durationMs: int
    inputSummary: dict = Field(default_factory=dict)
    outputSummary: dict = Field(default_factory=dict)
    errorCode: str | None = None
    errorMessage: str | None = None
    exceptionType: str | None = None
    payload: dict = Field(default_factory=dict)


class AIRunTraceResponse(BaseModel):
    runId: str
    traceId: str
    status: str
    spans: list[AIRunTraceSpanDTO]


class AIRunTraceTreeNodeDTO(AIRunTraceSpanDTO):
    children: list["AIRunTraceTreeNodeDTO"] = Field(default_factory=list)


class AIRunTraceTreeResponse(BaseModel):
    runId: str
    traceId: str
    status: str
    tree: list[AIRunTraceTreeNodeDTO]


class AIRunOtelSpanDTO(BaseModel):
    traceId: str
    spanId: str
    parentSpanId: str | None = None
    name: str
    kind: str
    startTime: str | None = None
    endTime: str | None = None
    durationMs: int
    status: dict = Field(default_factory=dict)
    resource: dict = Field(default_factory=dict)
    attributes: dict = Field(default_factory=dict)


class AIRunTraceOtelResponse(BaseModel):
    runId: str
    traceId: str
    status: str
    schemaUrl: str
    serviceName: str
    spans: list[AIRunOtelSpanDTO]


class AIRunLLMExchangeDTO(BaseModel):
    id: str
    runId: str
    conversationId: str | None = None
    traceId: str
    spanId: str | None = None
    providerRound: int
    attemptIndex: int
    mode: str
    model: str
    requestToolCount: int = 0
    requestToolNames: list[str] = Field(default_factory=list)
    responseToolCallCount: int = 0
    responseToolCallNames: list[str] = Field(default_factory=list)
    payloadIncluded: bool = True
    requestMessages: list = Field(default_factory=list)
    requestTools: list = Field(default_factory=list)
    requestOptions: dict = Field(default_factory=dict)
    requestOriginalDigest: str = ""
    requestOriginalBytes: int = 0
    requestDigest: str = ""
    requestBytes: int = 0
    requestTruncated: bool = False
    responseMessage: dict = Field(default_factory=dict)
    responseText: str | None = None
    responseToolCalls: list = Field(default_factory=list)
    streamChunks: list = Field(default_factory=list)
    responseOriginalDigest: str = ""
    responseOriginalBytes: int = 0
    responseDigest: str = ""
    responseBytes: int = 0
    responseTruncated: bool = False
    inputTokens: int | None = None
    outputTokens: int | None = None
    totalTokens: int | None = None
    cachedTokens: int | None = None
    estimatedCostUsd: float | None = None
    tokenUsage: dict = Field(default_factory=dict)
    status: str
    errorCode: str | None = None
    errorMessage: str | None = None
    startedAt: datetime
    endedAt: datetime | None = None
    durationMs: int


class AIRunLLMExchangeResponse(BaseModel):
    runId: str
    traceId: str
    exchanges: list[AIRunLLMExchangeDTO]


class AIQualityWindowDTO(BaseModel):
    limit: int
    days: int | None = None


class AIQualityTotalsDTO(BaseModel):
    skillExecutionCount: int = 0
    completedSkillExecutionCount: int = 0
    toolCallCount: int = 0
    draftCount: int = 0
    approvalRequestCount: int = 0
    clarificationCount: int = 0
    approvalApprovedCount: int = 0
    approvalRejectedCount: int = 0
    routeSelectionCount: int = 0
    draftValidationCandidateCount: int = 0
    draftValidationAttemptCount: int = 0
    draftFirstPassSuccessCount: int = 0
    invalidIdentityRejectedCount: int = 0
    toolBudgetExhaustedCount: int = 0
    continuationStartedCount: int = 0
    continuationCompletedCount: int = 0
    continuationRejectedCount: int = 0
    totalDurationMs: int = 0
    averageDurationMs: int = 0


class AITraceQualityMetricsDTO(BaseModel):
    traceSpanCount: int = 0
    llmExchangeCount: int = 0
    failedSpanCount: int = 0
    failedExchangeCount: int = 0
    averageProviderDurationMs: int = 0
    averageToolDurationMs: int = 0
    averageScriptDurationMs: int = 0
    averageProviderRounds: int = 0
    errorCodes: dict[str, int] = Field(default_factory=dict)
    spanTypeCounts: dict[str, int] = Field(default_factory=dict)
    spanStatusCounts: dict[str, int] = Field(default_factory=dict)
    exchangeStatusCounts: dict[str, int] = Field(default_factory=dict)


class AIQualityRateMetricDTO(BaseModel):
    numerator: int = 0
    denominator: int = 0
    rate: float | None = None


class AIOperationalQualityMetricsDTO(BaseModel):
    draftFirstPassRate: AIQualityRateMetricDTO = Field(default_factory=AIQualityRateMetricDTO)
    continuationCompletionRate: AIQualityRateMetricDTO = Field(default_factory=AIQualityRateMetricDTO)
    approvalUneditedRate: AIQualityRateMetricDTO = Field(default_factory=AIQualityRateMetricDTO)
    invalidIdentityRejectedCount: int = 0
    toolBudgetExhaustedCount: int = 0
    continuationRejectedCount: int = 0


class AITokenUsageWindowDTO(BaseModel):
    hours: int = 0
    exchangeCount: int = 0
    inputTokens: int = 0
    outputTokens: int = 0
    totalTokens: int = 0
    cachedTokens: int = 0
    estimatedCostUsd: float = 0.0


class AITokenUsageMetricsDTO(BaseModel):
    windows: dict[str, AITokenUsageWindowDTO] = Field(default_factory=dict)


class AIQualityRecentRunDTO(BaseModel):
    id: str
    agent_key: str
    intent: str
    status: str
    model: str = ""
    created_at: datetime
    duration_ms: int = 0
    error_code: str | None = None
    routing_skills: list[str] = Field(default_factory=list)
    clarification_count: int = 0
    approval_request_count: int = 0
    approval_approved_count: int = 0
    approval_rejected_count: int = 0


class AIQualityMetricsResponse(BaseModel):
    family_id: str
    window: AIQualityWindowDTO
    run_count: int = 0
    status_counts: dict[str, int] = Field(default_factory=dict)
    intent_counts: dict[str, int] = Field(default_factory=dict)
    routing_skill_counts: dict[str, int] = Field(default_factory=dict)
    clarification_reasons: dict[str, int] = Field(default_factory=dict)
    clarification_by_skill: dict[str, int] = Field(default_factory=dict)
    approval_by_draft_type: dict[str, dict[str, int]] = Field(default_factory=dict)
    skill_diagnostics: dict[str, int] = Field(default_factory=dict)
    skill_status_counts: dict[str, int] = Field(default_factory=dict)
    totals: AIQualityTotalsDTO
    trace_metrics: AITraceQualityMetricsDTO = Field(default_factory=AITraceQualityMetricsDTO)
    operational_metrics: AIOperationalQualityMetricsDTO = Field(default_factory=AIOperationalQualityMetricsDTO)
    token_usage: AITokenUsageMetricsDTO = Field(default_factory=AITokenUsageMetricsDTO)
    recent_runs: list[AIQualityRecentRunDTO] = Field(default_factory=list)


class AIResponseIncludedDTO(BaseModel):
    result_cards: list[AIResultCardDTO] = Field(default_factory=list)
    drafts: list[AITaskDraftDTO] = Field(default_factory=list)
    approvals: list[AIApprovalRequestDTO] = Field(default_factory=list)


class AIChatResponse(BaseModel):
    conversation_id: str
    message: AIMessageDTO
    run: AIRunDTO
    events: list[AIRunEventDTO] = Field(default_factory=list)
    snapshot_sequence: int | None = None
    timeline_events: list[AITimelineEventDTO] = Field(default_factory=list)
    included: AIResponseIncludedDTO = Field(default_factory=AIResponseIncludedDTO)


class AIToolRegistryItemDTO(BaseModel):
    name: str
    display_name: str
    description: str
    permission: str
    side_effect: Literal["read", "draft", "write", "control"]
    requires_confirmation: bool
    requires_followup: bool = False
    terminal_output: bool = False
    followup_hint: str = ""
    output_types: list[str] = Field(default_factory=list)
    draft_types: list[str] = Field(default_factory=list)
    input_schema: dict = Field(default_factory=dict)
    output_schema: dict = Field(default_factory=dict)


class AISkillRegistryItemDTO(BaseModel):
    key: str
    name: str
    description: str
    runner: str = "markdown"
    examples: list[str] = Field(default_factory=list)
    context_policy: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    scripts: list[str] = Field(default_factory=list)
    output_types: list[str] = Field(default_factory=list)
    draft_types: list[str] = Field(default_factory=list)
    draft_contract: dict = Field(default_factory=dict)
    route_hints: list[str] = Field(default_factory=list)
    tool_budget: dict = Field(default_factory=dict)
    completion_policy: dict = Field(default_factory=dict)
    approval_policy: str
    intent: str
    agent_key: str


class AIProfileRegistryItemDTO(BaseModel):
    key: str
    initial_skill_keys: list[str] = Field(default_factory=list)
    response_style: str = ""
    allowed_surface: str | None = None
    matcher: dict = Field(default_factory=dict)
    capability_policy: dict = Field(default_factory=dict)
    budget_config: dict = Field(default_factory=dict)
    route_hints: list[dict] = Field(default_factory=list)
    system_prompt_addon_present: bool = False
    default: bool = False


class AIRegistryResponse(BaseModel):
    skills: list[AISkillRegistryItemDTO] = Field(default_factory=list)
    tools: list[AIToolRegistryItemDTO] = Field(default_factory=list)
    profiles: list[AIProfileRegistryItemDTO] = Field(default_factory=list)
    recipe_cook_contracts: RecipeCookContractsProbe | None = None


class AIApprovalDecisionRequest(BaseModel):
    decision: AIApprovalDecision
    draft_version: int = 1
    changeset_version: int | None = None
    values: dict = Field(default_factory=dict)
    comment: str | None = None


class AIHumanInputResponseRequest(BaseModel):
    selected_option_ids: list[str] = Field(default_factory=list, max_length=20)
    text: str | None = Field(default=None, max_length=2000)


class AIApprovalDecisionResponse(BaseModel):
    approval: AIApprovalRequestDTO
    draft: AITaskDraftDTO | None = None
    changeset: dict | None = None
    operation: dict | None = None
    operations: list[dict] = Field(default_factory=list)
    business_entity: dict | None = None
    operation_result: AIOperationResultProjectionOut | None = None
    result_part: AIMessagePartDTO | None = None
    artifacts: list[AIOperationResultArtifactDTO] = Field(default_factory=list)
    cache_scopes: list[AICacheScope] = Field(default_factory=list)


class AIChangesetRevertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: str = Field(min_length=1, max_length=120)

    @model_validator(mode="before")
    @classmethod
    def normalize_keys(cls, value):
        if isinstance(value, dict) and "clientRequestId" in value and "client_request_id" not in value:
            normalized = dict(value)
            normalized["client_request_id"] = normalized.pop("clientRequestId")
            return normalized
        return value


class AIChangesetRevertResponse(BaseModel):
    changeset_id: str
    status: Literal["reverted"]
    reverted_operation_ids: list[str] = Field(default_factory=list)
    result_card: dict | None = None
    cache_scopes: list[AICacheScope] = Field(default_factory=list)
    server_now: datetime
    replayed: bool = False
