from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.ai.evals.models import RateMetric


BENCHMARK_CASE_IDS: tuple[str, ...] = (
    "baseline.tonight_recommendation",
    "baseline.cooking_pause_and_next",
    "baseline.five_day_dinner_and_shopping",
)


class HarnessBenchmarkStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["user_message", "steer_or_followup"] = "user_message"
    message: str = Field(min_length=1, max_length=1000)
    fallbackClarificationAnswer: str | None = Field(default=None, max_length=500)
    maxApprovalRounds: int = Field(default=8, ge=0, le=20)
    maxHumanInputRounds: int = Field(default=2, ge=0, le=5)


class HarnessBenchmarkExpectations(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expectedTerminalStatus: Literal["completed", "waiting_approval", "waiting_human_input"] = "completed"
    expectedCardTypes: list[str] = Field(default_factory=list)
    minRecommendationCount: int = Field(default=0, ge=0)
    requiredToolsAny: list[str] = Field(default_factory=list)
    requiredToolsAll: list[str] = Field(default_factory=list)
    forbiddenTools: list[str] = Field(default_factory=list)
    forbidDraftCreation: bool = False
    requiredUiActionTypes: list[str] = Field(default_factory=list)
    requiredUiTimerId: str | None = None
    expectUiRequiresConfirmation: bool | None = None
    maxFinalTextChars: int | None = Field(default=None, ge=1)
    expectTransientHistoryPurged: bool = False
    requiredPlanDates: list[str] = Field(default_factory=list)
    requiredPlanMealType: Literal["breakfast", "lunch", "dinner", "snack"] | None = None
    requiredPlanNoteMatches: dict[str, list[str]] = Field(default_factory=dict)
    minPendingShoppingItems: int = Field(default=0, ge=0)
    forbiddenRecipeIds: list[str] = Field(default_factory=list)
    forbiddenFoodIds: list[str] = Field(default_factory=list)
    forbiddenTextSnippets: list[str] = Field(default_factory=list)


class HarnessBenchmarkCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schemaVersion: Literal["harness_benchmark_case.v1"] = "harness_benchmark_case.v1"
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]+$")
    title: str = Field(min_length=1, max_length=120)
    category: Literal["query", "cooking_control", "long_horizon_composite"]
    quickTask: str | None = Field(default=None, max_length=80)
    persistHistory: bool = True
    subject: dict[str, Any] = Field(default_factory=dict)
    steps: list[HarnessBenchmarkStep] = Field(min_length=1, max_length=6)
    expectations: HarnessBenchmarkExpectations

    @model_validator(mode="after")
    def validate_case_constraints(self) -> "HarnessBenchmarkCase":
        if not self.persistHistory and self.quickTask != "cooking_assistant":
            raise ValueError("only cooking_assistant benchmark cases may set persistHistory=False")
        if not self.persistHistory and len(self.steps) > 1:
            raise ValueError("transient persistHistory=False benchmark cases must be single-step")
        return self


class ToolSchemaSizeItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    sideEffect: Literal["read", "draft", "write", "control"]
    schemaChars: int = Field(ge=0)
    estimatedTokens: int = Field(ge=0)


class ToolCatalogAudit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    totalToolCount: int = Field(ge=0)
    draftToolCount: int = Field(ge=0)
    readToolCount: int = Field(ge=0)
    controlToolCount: int = Field(ge=0)
    totalSchemaChars: int = Field(ge=0)
    draftSchemaChars: int = Field(ge=0)
    estimatedTotalSchemaTokens: int = Field(ge=0)
    estimatedDraftSchemaTokens: int = Field(ge=0)
    largestTools: list[ToolSchemaSizeItem] = Field(default_factory=list)


class BenchmarkProviderMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["real", "dry_run", "test_fake"]
    adapterKind: str = Field(min_length=1, max_length=64)
    protocol: str = Field(default="chat", min_length=1, max_length=32)
    model: str = Field(min_length=1, max_length=120)
    endpointHost: str | None = Field(default=None, max_length=255)
    promptCacheEnabled: bool = True
    waveLabel: str = Field(default="wave0-v1", min_length=1, max_length=64)
    gitSha: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def reject_sensitive_values(self) -> "BenchmarkProviderMetadata":
        for field_name in ("adapterKind", "protocol", "model", "endpointHost", "waveLabel"):
            value = getattr(self, field_name)
            if isinstance(value, str):
                lowered = value.lower()
                if "bearer " in lowered or "sk-" in lowered or "api_key=" in lowered or "apikey=" in lowered:
                    raise ValueError(f"provider metadata field {field_name} must not contain credentials")
        return self


class HarnessBenchmarkSample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schemaVersion: Literal["harness_benchmark_sample.v1"] = "harness_benchmark_sample.v1"
    caseId: str
    sampleIndex: int = Field(ge=0)
    passed: bool
    failures: list[str] = Field(default_factory=list)
    runIds: list[str] = Field(default_factory=list)
    terminalStatuses: list[str] = Field(default_factory=list)
    modelRounds: int = Field(default=0, ge=0)
    toolCallCount: int = Field(default=0, ge=0)
    toolBreakdown: dict[str, int] = Field(default_factory=dict)
    firstUsefulEventMs: int | None = Field(default=None, ge=0)
    totalDurationMs: int = Field(default=0, ge=0)
    inputTokens: int | None = Field(default=None, ge=0)
    cachedTokens: int | None = Field(default=None, ge=0)
    outputTokens: int | None = Field(default=None, ge=0)
    totalTokens: int | None = Field(default=None, ge=0)
    cachedTokenRatio: float | None = Field(default=None, ge=0, le=1)
    estimatedCostUsd: float | None = Field(default=None, ge=0)
    manualApprovalCount: int = Field(default=0, ge=0)
    autoExecutionCount: int = Field(default=0, ge=0)
    humanInputCount: int = Field(default=0, ge=0)
    invalidIdentityWriteCount: int = Field(default=0, ge=0)
    prefixHashes: list[str] = Field(default_factory=list)
    cardTypes: list[str] = Field(default_factory=list)
    finalTextChars: int = Field(default=0, ge=0)


class HarnessBenchmarkCaseSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    caseId: str
    title: str
    category: Literal["query", "cooking_control", "long_horizon_composite"]
    sampleCount: int = Field(ge=1)
    passedSampleCount: int = Field(ge=0)
    passAt1: RateMetric
    passAllK: bool
    avgModelRounds: float | None = Field(default=None, ge=0)
    avgToolCallCount: float | None = Field(default=None, ge=0)
    firstUsefulResultP50Ms: float | None = Field(default=None, ge=0)
    firstUsefulResultP95Ms: float | None = Field(default=None, ge=0)
    totalDurationP95Ms: float | None = Field(default=None, ge=0)
    avgManualApprovalCount: float | None = Field(default=None, ge=0)
    cachedTokenRatio: float | None = Field(default=None, ge=0, le=1)
    costPerSuccessfulTaskUsd: float | None = Field(default=None, ge=0)
    invalidIdentityWriteCount: int = Field(default=0, ge=0)
    samples: list[HarnessBenchmarkSample] = Field(min_length=1)


class HarnessBenchmarkSummaryMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passAt1: RateMetric
    passAllKRate: RateMetric
    samplesPerCase: int = Field(ge=1)
    avgModelRounds: float | None = Field(default=None, ge=0)
    avgToolCallCount: float | None = Field(default=None, ge=0)
    firstUsefulResultP50Ms: float | None = Field(default=None, ge=0)
    firstUsefulResultP95Ms: float | None = Field(default=None, ge=0)
    totalDurationP95Ms: float | None = Field(default=None, ge=0)
    costPerSuccessfulTaskUsd: float | None = Field(default=None, ge=0)
    cachedTokenRatio: float | None = Field(default=None, ge=0, le=1)
    avgManualApprovalCount: float | None = Field(default=None, ge=0)
    invalidIdentityWriteCount: int = Field(default=0, ge=0)


class HarnessBenchmarkReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schemaVersion: Literal["harness_benchmark_report.v1"] = "harness_benchmark_report.v1"
    generatedAt: datetime
    provider: BenchmarkProviderMetadata
    toolCatalogAudit: ToolCatalogAudit
    summary: HarnessBenchmarkSummaryMetrics
    cases: list[HarnessBenchmarkCaseSummary] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_case_ids(self) -> "HarnessBenchmarkReport":
        case_ids = [item.caseId for item in self.cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("benchmark report caseId values must be unique")
        return self


class MetricDelta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric: str
    baseline: float | None
    candidate: float | None
    delta: float | None
    percentChange: float | None
    direction: Literal["higher_is_better", "lower_is_better", "zero_required"]
    status: Literal["improved", "regressed", "unchanged", "unavailable"]


class CaseComparisonDelta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    caseId: str
    title: str
    metrics: list[MetricDelta]


class HarnessBenchmarkDiff(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schemaVersion: Literal["harness_benchmark_diff.v1"] = "harness_benchmark_diff.v1"
    generatedAt: datetime
    baselineWaveLabel: str
    candidateWaveLabel: str
    baselineModel: str
    candidateModel: str
    summaryMetrics: list[MetricDelta]
    toolCatalogMetrics: list[MetricDelta]
    cases: list[CaseComparisonDelta]
    regressions: list[str] = Field(default_factory=list)
