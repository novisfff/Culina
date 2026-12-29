import { useEffect, useState, type FormEvent } from 'react';
import type {
  CookRecipePreviewItem,
  CookRecipePreviewResponse,
  CookRecipeShortage,
  MealType,
  MediaAsset,
} from '../../api/types/recipe';
import type {
  MealLogCandidate,
  RecordMealTarget,
} from '../../api/types/meal';
import { MealCandidateSelector } from '../../features/meals/MealCandidateSelector';
import type { MealComposerFood } from '../../features/meals/MealComposerModel';
import { formatDate } from '../../lib/ui';
import {
  ActionButton,
  DropdownSelect,
  FormActions,
  StarRatingInput,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../ui-kit';
import { MEAL_TYPE_OPTIONS } from './RecipeWorkspaceOptions';
import {
  formatCookPreviewRequestLabel,
  formatCookQuantity,
  getCookFinishStepStatus,
  isPresenceOnlyCookPreviewItem,
  isPresenceShortage,
  type CookFinishStepId,
  type RecipeCookSessionState,
} from './RecipeWorkspaceModel';

export type RecipeCookFinishSuccess = {
  message: string;
  mealLogId: string;
  cookLogId?: string;
  revertibleUntil?: string | null;
  canRevert?: boolean;
};

type RecipeCookFinishDialogProps = {
  recipeTitle: string;
  recipeCover?: MediaAsset | null;
  cookPreview: CookRecipePreviewResponse | null;
  cookPreviewError: string | null;
  isCookPreviewLoading: boolean;
  session: RecipeCookSessionState;
  isCooking?: boolean;
  isRevertingCook?: boolean;
  revertError?: string | null;
  submitDisabled: boolean;
  statusMessage?: string | null;
  success?: RecipeCookFinishSuccess | null;
  /** Authoritative candidates for target selection (Task 16). */
  candidates?: MealLogCandidate[];
  candidateMode?: 'none' | 'single' | 'multi';
  selectedCandidateId?: string | null;
  target?: RecordMealTarget;
  targetNeedsReconfirm?: boolean;
  onTargetChange?: (target: RecordMealTarget, selectedCandidateId?: string | null) => void;
  onUpdateSession: (patch: Partial<RecipeCookSessionState>) => void;
  onClose: () => void;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  onFinishAndReturn?: () => void;
  onViewMeal?: () => void;
  onRevertCook?: () => Promise<void> | void;
};

const COOK_FINISH_STEPS: Array<{ id: CookFinishStepId; label: string }> = [
  { id: 'confirm', label: '库存核对' },
  { id: 'feedback', label: '本次反馈' },
];

function addUniqueStep(items: CookFinishStepId[], stepId: CookFinishStepId) {
  return items.includes(stepId) ? items : [...items, stepId];
}

function removeStep(items: CookFinishStepId[], stepId: CookFinishStepId) {
  return items.filter((item) => item !== stepId);
}

function getServingsValidationError(rawServings: string): string | null {
  const trimmed = rawServings.trim();
  if (!trimmed) {
    return '请填写本次份量（大于 0）';
  }
  const numeric = Number(trimmed);
  if (!Number.isFinite(numeric) || numeric <= 0) {
    return '本次份量需大于 0';
  }
  return null;
}

function formatBatchSummary(batch: CookRecipePreviewItem['batches'][number]) {
  const expiryText = batch.expiry_date ? `到期 ${formatDate(batch.expiry_date)}` : '未填写到期日';
  return `${batch.storage_location} · ${expiryText}`;
}

function formatShortageRowStatus(item: CookRecipeShortage) {
  if (isPresenceShortage(item)) {
    return '家里暂无可用库存，本次跳过不扣';
  }
  if (item.available_quantity > 0) {
    return `现有 ${formatCookQuantity(item.available_quantity)} ${item.unit}，先扣现有库存`;
  }
  return '暂无可用库存，本次跳过不扣';
}

function formatShortageRowBadge(item: CookRecipeShortage) {
  if (isPresenceShortage(item)) {
    return '需补充';
  }
  return `缺 ${formatCookQuantity(item.missing_quantity)} ${item.unit}`;
}

function DeductibleGroup(props: { deductibleItems: CookRecipePreviewItem[] }) {
  if (props.deductibleItems.length === 0) {
    return (
      <section className="recipe-cook-finish-group recipe-cook-finish-group-deduct is-quiet" aria-label="库存扣减预览">
        <div className="recipe-cook-finish-group-head is-standalone">
          <div className="recipe-cook-finish-group-title">
            <strong>本次无需扣减数量</strong>
            <small>没有需要扣减的可计量库存，确认后直接记录用餐</small>
          </div>
          <span className="recipe-cook-finish-group-badge is-ok">0 项</span>
        </div>
      </section>
    );
  }

  return (
    <section className="recipe-cook-finish-group recipe-cook-finish-group-deduct" aria-label="预计扣减库存">
      <div className="recipe-cook-finish-group-head">
        <div className="recipe-cook-finish-group-title">
          <strong>预计扣减库存</strong>
          <small>按保质期优先扣减家里现有批次</small>
        </div>
        <span className="recipe-cook-finish-group-badge is-ok">{props.deductibleItems.length} 项</span>
      </div>
      <div className="recipe-cook-finish-group-rows">
        {props.deductibleItems.map((item, index) => (
          <article key={`${item.ingredient_id}-${item.unit}-${index}`} className="recipe-cook-preview-row">
            <div className="recipe-cook-preview-row-main">
              <h3>{item.ingredient_name}</h3>
              {item.batches.length === 1 ? (
                <p className="recipe-cook-preview-row-sub">{formatBatchSummary(item.batches[0]!)}</p>
              ) : item.batches.length > 1 ? (
                <div className="recipe-cook-preview-batches">
                  {item.batches.map((batch) => (
                    <p key={batch.inventory_item_id}>
                      <strong>{formatCookQuantity(batch.quantity)} {batch.unit}</strong>
                      <span>{formatBatchSummary(batch)}</span>
                    </p>
                  ))}
                </div>
              ) : null}
              {item.deduction_note ? <p className="recipe-cook-preview-note">{item.deduction_note}</p> : null}
            </div>
            <span className="recipe-cook-preview-qty">-{formatCookPreviewRequestLabel(item)}</span>
          </article>
        ))}
      </div>
    </section>
  );
}

function ShortageGroup(props: { shortages: CookRecipeShortage[] }) {
  if (props.shortages.length === 0) return null;

  return (
    <section className="recipe-cook-finish-group recipe-cook-finish-group-shortages is-warning" aria-label="缺少食材提醒">
      <div className="recipe-cook-finish-group-head">
        <div className="recipe-cook-finish-group-title">
          <strong>缺少食材提醒</strong>
          <small>不影响完成烹饪；现有库存不足部分仅保留提醒，不会扣成负数</small>
        </div>
        <span className="recipe-cook-finish-group-badge is-warning">{props.shortages.length} 项</span>
      </div>
      <div className="recipe-cook-finish-group-rows">
        {props.shortages.map((item) => (
          <article
            key={`${item.ingredient_id ?? item.ingredient_name}-${item.unit}-${item.shortage_type ?? 'quantity'}`}
            className="recipe-cook-shortage-row"
          >
            <div className="recipe-cook-shortage-row-main">
              <h3>{item.ingredient_name}</h3>
              <p className="recipe-cook-shortage-row-sub">{formatShortageRowStatus(item)}</p>
            </div>
            <span className="recipe-cook-shortage-badge">{formatShortageRowBadge(item)}</span>
          </article>
        ))}
      </div>
    </section>
  );
}

function PresenceOnlyGroup(props: { presenceOnlyItems: CookRecipePreviewItem[] }) {
  const presenceNames = Array.from(
    new Set(props.presenceOnlyItems.map((item) => item.ingredient_name).filter(Boolean)),
  );
  if (presenceNames.length === 0) return null;

  return (
    <section
      className="recipe-cook-finish-group recipe-cook-finish-group-presence is-quiet"
      aria-label="仅记有无的常备食材"
    >
      <div className="recipe-cook-finish-group-head">
        <div className="recipe-cook-finish-group-title">
          <strong>常备调料 · 不扣减库存</strong>
          <small>仅记有无的食材已确认在库，本次不会扣减数量</small>
        </div>
        <span className="recipe-cook-finish-group-badge is-neutral">{presenceNames.length} 项在库</span>
      </div>
      <div className="recipe-cook-presence-body">
        <div className="recipe-cook-presence-chips">
          {presenceNames.map((name) => (
            <span key={name} className="recipe-cook-presence-chip">
              <span className="recipe-cook-presence-dot" aria-hidden="true" />
              <span>{name}</span>
            </span>
          ))}
        </div>
      </div>
    </section>
  );
}

export function RecipeCookFinishDialog(props: RecipeCookFinishDialogProps) {
  const [activeStepId, setActiveStepId] = useState<CookFinishStepId>('confirm');
  const [completedStepIds, setCompletedStepIds] = useState<CookFinishStepId[]>([]);
  const [skippedStepIds, setSkippedStepIds] = useState<CookFinishStepId[]>([]);
  const [servingsTouched, setServingsTouched] = useState(false);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const successRevertibleUntil = props.success?.revertibleUntil ?? null;
  const successCanRevertFlag = Boolean(props.success?.canRevert);
  useEffect(() => {
    if (!successCanRevertFlag || !successRevertibleUntil) return;
    const deadlineMs = Date.parse(successRevertibleUntil);
    if (Number.isNaN(deadlineMs)) return;
    setNowMs(Date.now());
    const remainingMs = deadlineMs - Date.now();
    if (remainingMs <= 0) return;
    const timer = window.setTimeout(() => setNowMs(Date.now()), Math.min(remainingMs + 50, 60_000));
    const interval = window.setInterval(() => setNowMs(Date.now()), 15_000);
    return () => {
      window.clearTimeout(timer);
      window.clearInterval(interval);
    };
  }, [successCanRevertFlag, successRevertibleUntil]);

  const activeStepIndex = COOK_FINISH_STEPS.findIndex((step) => step.id === activeStepId);
  const activeStep = COOK_FINISH_STEPS[activeStepIndex] ?? COOK_FINISH_STEPS[0];
  const isFeedbackStep = activeStep.id === 'feedback';
  const previewItems = props.cookPreview?.preview_items ?? [];
  const deductibleItems = previewItems.filter((item) => !isPresenceOnlyCookPreviewItem(item));
  const presenceOnlyItems = previewItems.filter((item) => isPresenceOnlyCookPreviewItem(item));
  const shortages = props.cookPreview?.shortages ?? [];
  const hasInventoryAttention = shortages.length > 0 || Boolean(props.cookPreviewError);
  const hasFeedback = Boolean(props.session.rating || props.session.adjustments.trim() || props.session.resultNote.trim());
  const isCooking = Boolean(props.isCooking);
  const success = props.success ?? null;
  const target = props.target ?? { kind: 'new' as const };
  const candidates = props.candidates ?? [];
  const servingsError = getServingsValidationError(props.session.servings);
  const showServingsError = Boolean(servingsError);
  const mealTypeLabel = MEAL_TYPE_OPTIONS.find((item) => item.value === props.session.mealType)?.label ?? '晚餐';
  const matchedCandidate = target.kind === 'existing'
    ? candidates.find((candidate) => candidate.meal_log_id === target.meal_log_id) ?? null
    : null;
  const mealRecordHeadline = target.kind === 'existing' ? '将合并至已有餐食记录' : '将新建 1 条餐食记录';
  const mealRecordCompactLabel = target.kind === 'existing' ? `合并${mealTypeLabel}` : `新建${mealTypeLabel}`;
  const mealRecordDetail = matchedCandidate?.foods?.length
    ? `${formatDate(props.session.date)} · ${mealTypeLabel}（含 ${matchedCandidate.foods.slice(0, 2).map((food) => food.name).join('、')}）`
    : `${formatDate(props.session.date)} · ${mealTypeLabel}`;
  const isSubmitBlocked = Boolean(props.submitDisabled || servingsError);

  function closeIfAllowed() {
    if (success) {
      props.onFinishAndReturn?.();
      return;
    }
    if (!isCooking) {
      props.onClose();
    }
  }

  function markCompleted(stepId: CookFinishStepId) {
    setCompletedStepIds((current) => addUniqueStep(current, stepId));
    setSkippedStepIds((current) => removeStep(current, stepId));
  }

  function goToFeedbackStep() {
    setServingsTouched(true);
    if (servingsError) return;
    markCompleted('confirm');
    setActiveStepId('feedback');
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    setServingsTouched(true);
    if (servingsError) {
      event.preventDefault();
      setActiveStepId('confirm');
      return;
    }
    markCompleted('confirm');
    if (isFeedbackStep && !hasFeedback) {
      setSkippedStepIds((current) => addUniqueStep(current, 'feedback'));
    } else if (isFeedbackStep) {
      markCompleted('feedback');
    }
    props.onSubmit(event);
  }

  function renderSummaryStrip() {
    const stockSummaryTitle = props.isCookPreviewLoading
      ? '核对中…'
      : props.cookPreviewError
        ? '预览失败'
        : !props.cookPreview
          ? '等待核对'
          : deductibleItems.length > 0
            ? `扣减 ${deductibleItems.length} 项`
            : '本次不扣减';
    const stockToneClass =
      !props.isCookPreviewLoading && !props.cookPreviewError && props.cookPreview && deductibleItems.length === 0
        ? 'is-ok'
        : '';

    const shortageSummaryTitle = props.isCookPreviewLoading
      ? '计算中…'
      : props.cookPreviewError
        ? '暂不可用'
        : !props.cookPreview
          ? '待确认'
          : shortages.length > 0
            ? `${shortages.length} 项不足`
            : '库存充足';
    const shortageToneClass =
      props.cookPreviewError || shortages.length > 0
        ? 'is-warning'
        : !props.isCookPreviewLoading && props.cookPreview
          ? 'is-ok'
          : '';

    return (
      <div className="recipe-cook-finish-summary-grid" aria-label="本次完成概览">
        <div className="recipe-cook-finish-summary-cell">
          <span>库存扣减</span>
          <strong className={stockToneClass}>{stockSummaryTitle}</strong>
        </div>
        <div className="recipe-cook-finish-summary-cell">
          <span>缺料提醒</span>
          <strong className={shortageToneClass}>{shortageSummaryTitle}</strong>
        </div>
        <div className="recipe-cook-finish-summary-cell">
          <span>餐食记录</span>
          <strong>{mealRecordCompactLabel}</strong>
        </div>
      </div>
    );
  }

  function renderConfirmStep() {
    const draftFoods: MealComposerFood[] = [
      {
        kind: 'existing',
        food_id: 'recipe-food',
        name: props.recipeTitle,
        servings: Number(props.session.servings) || 1,
        cover: props.recipeCover ?? null,
      },
    ];
    const candidateMode = props.candidateMode ?? 'none';
    const selectedCandidateId = props.selectedCandidateId ?? null;

    return (
      <div className="recipe-cook-finish-pane">
        <div className="recipe-cook-finish-meta-wrap">
          <div className="recipe-cook-finish-meta-grid">
            <label className="recipe-cook-finish-field">
              <span>本次份量</span>
              <input
                className={showServingsError ? 'text-input is-invalid' : 'text-input'}
                type="number"
                min="0.5"
                step="0.5"
                aria-invalid={showServingsError}
                aria-describedby={showServingsError ? 'recipe-cook-servings-error' : undefined}
                value={props.session.servings}
                disabled={isCooking}
                onBlur={() => setServingsTouched(true)}
                onChange={(event) => {
                  setServingsTouched(true);
                  props.onUpdateSession({ servings: event.target.value });
                }}
              />
            </label>
            <label className="recipe-cook-finish-field">
              <span>日期</span>
              <input
                className="text-input"
                type="date"
                value={props.session.date}
                disabled={isCooking}
                onChange={(event) => props.onUpdateSession({ date: event.target.value })}
              />
            </label>
            <label className="recipe-cook-finish-field">
              <span>餐次</span>
              <DropdownSelect
                ariaLabel="选择餐次"
                placeholder="选择餐次"
                value={props.session.mealType}
                options={MEAL_TYPE_OPTIONS}
                disabled={isCooking}
                onChange={(mealType) => props.onUpdateSession({ mealType: mealType as MealType })}
              />
            </label>
          </div>
          {showServingsError ? (
            <p id="recipe-cook-servings-error" className="recipe-cook-finish-field-error" role="alert">
              {servingsError}
            </p>
          ) : null}
        </div>

        {props.targetNeedsReconfirm ? (
          <p className="subtle recipe-cook-finish-reconfirm" role="status">
            日期或餐次已变更，请重新确认要记入的目标餐。
          </p>
        ) : null}

        <MealCandidateSelector
          mode={candidateMode}
          mealType={props.session.mealType}
          candidates={candidates}
          selectedCandidateId={selectedCandidateId}
          target={target}
          draftFoods={draftFoods}
          disabled={isCooking}
          className="recipe-cook-finish-candidates"
          onTargetChange={(nextTarget, nextSelectedId) => {
            props.onTargetChange?.(nextTarget, nextSelectedId ?? null);
          }}
        />

        {renderSummaryStrip()}

        <div className="recipe-cook-finish-preview">
          {props.isCookPreviewLoading ? (
            <section className="recipe-cook-finish-group is-quiet">
              <div className="recipe-cook-finish-group-head is-standalone">
                <div className="recipe-cook-finish-group-title">
                  <strong>正在计算扣减预览…</strong>
                  <small>核对完成后即可确认</small>
                </div>
              </div>
            </section>
          ) : props.cookPreviewError ? (
            <section className="recipe-cook-finish-group is-warning">
              <div className="recipe-cook-finish-group-head is-standalone">
                <div className="recipe-cook-finish-group-title">
                  <strong>暂时无法预览</strong>
                  <small>{props.cookPreviewError}</small>
                </div>
              </div>
            </section>
          ) : (
            <div className={shortages.length > 0 ? 'recipe-cook-finish-groups has-shortages' : 'recipe-cook-finish-groups'}>
              <DeductibleGroup deductibleItems={deductibleItems} />
              <ShortageGroup shortages={shortages} />
              <PresenceOnlyGroup presenceOnlyItems={presenceOnlyItems} />
            </div>
          )}
        </div>

        <p className="recipe-cook-finish-auto-record">
          <svg
            className="recipe-cook-finish-check-icon"
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="M3.5 8.5 6.5 11.5 12.5 4.5" />
          </svg>
          <span>
            完成后会自动记入用餐记录 · {mealRecordHeadline}（{mealRecordDetail}）
          </span>
        </p>
      </div>
    );
  }

  function renderFeedbackStep() {
    return (
      <div className="recipe-cook-finish-pane">
        <div className="recipe-cook-finish-field">
          <span>满意度（选填）</span>
          <StarRatingInput
            ariaLabel="满意度"
            emptyLabel="不评分"
            value={props.session.rating}
            disabled={isCooking}
            onChange={(rating) => props.onUpdateSession({ rating })}
          />
        </div>
        <label className="recipe-cook-finish-field">
          <span>做法调整 / 变体</span>
          <textarea
            className="text-input"
            rows={3}
            value={props.session.adjustments}
            disabled={isCooking}
            placeholder="例如：少放一勺油、番茄多炒 2 分钟出汁"
            onChange={(event) => props.onUpdateSession({ adjustments: event.target.value })}
          />
        </label>
        <label className="recipe-cook-finish-field">
          <span>本次结果</span>
          <textarea
            className="text-input"
            rows={3}
            value={props.session.resultNote}
            disabled={isCooking}
            placeholder="例如：孩子很喜欢，下次可以再少一点盐"
            onChange={(event) => props.onUpdateSession({ resultNote: event.target.value })}
          />
        </label>
        {renderSummaryStrip()}
      </div>
    );
  }

  const cookFinishFormId = 'recipe-cook-finish-form';

  if (success) {
    const deadlineMs = success.revertibleUntil ? Date.parse(success.revertibleUntil) : Number.NaN;
    const withinWindow = !Number.isNaN(deadlineMs) && deadlineMs >= nowMs;
    const canRevert = Boolean(success.canRevert && withinWindow && props.onRevertCook);
    const isRevertingCook = Boolean(props.isRevertingCook);
    return (
      <WorkspaceOverlayFrame
        rootClassName="recipe-workspace-overlay-root"
        busy={isRevertingCook}
        onClose={() => {
          if (!isRevertingCook) props.onFinishAndReturn?.();
        }}
        closeOnBackdrop={!isRevertingCook}
      >
        <WorkspaceModal
          title="烹饪完成"
          description={canRevert ? '已自动写入家庭用餐记录，可在有效期内撤销本次操作。' : '已自动写入家庭用餐记录。'}
          eyebrow="完成确认"
          busy={isRevertingCook}
          onClose={() => {
            if (!isRevertingCook) props.onFinishAndReturn?.();
          }}
          closeAriaLabel="关闭烹饪完成"
          className="recipe-cook-finish-modal"
          footerActions={
            <FormActions
              className="recipe-cook-finish-actions"
              primaryLabel="查看这餐"
              primaryType="button"
              primaryDisabled={isRevertingCook}
              onPrimary={() => props.onViewMeal?.()}
            >
              {canRevert ? (
                <ActionButton
                  tone="secondary"
                  type="button"
                  disabled={isRevertingCook}
                  onClick={() => {
                    void props.onRevertCook?.();
                  }}
                >
                  {isRevertingCook ? '正在撤销…' : '撤销本次做菜'}
                </ActionButton>
              ) : null}
              <ActionButton
                tone="secondary"
                type="button"
                disabled={isRevertingCook}
                onClick={() => props.onFinishAndReturn?.()}
              >
                完成并返回
              </ActionButton>
            </FormActions>
          }
        >
          <div className="recipe-cook-finish-success">
            <div className="recipe-cook-finish-success-hero">
              <span className="recipe-cook-finish-success-icon" aria-hidden="true">
                <svg
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2.6"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <path d="M5 12.5 9.8 17.3 19 7.5" />
                </svg>
              </span>
              <strong>烹饪完成</strong>
              <p role="status" aria-live="polite">{success.message}</p>
            </div>
            {props.revertError ? (
              <p className="recipe-cook-finish-status recipe-detail-revert-error" role="alert">
                {props.revertError}
              </p>
            ) : null}
          </div>
        </WorkspaceModal>
      </WorkspaceOverlayFrame>
    );
  }

  return (
    <WorkspaceOverlayFrame
      rootClassName="recipe-workspace-overlay-root"
      busy={isCooking}
      onClose={closeIfAllowed}
      closeOnBackdrop={!isCooking}
    >
      <WorkspaceModal
        title={`完成烹饪：${props.recipeTitle}`}
        description="确认份量、餐次与库存变化后即可完成。"
        eyebrow="完成确认"
        busy={isCooking}
        onClose={closeIfAllowed}
        closeAriaLabel="关闭完成烹饪确认"
        className="recipe-cook-finish-modal"
        footerActions={
          <FormActions
            className="recipe-cook-finish-actions"
            primaryLabel="确认完成"
            primaryType="submit"
            primaryForm={cookFinishFormId}
            primaryDisabled={isSubmitBlocked}
            isSubmitting={isCooking}
          >
            <ActionButton tone="tertiary" type="button" onClick={closeIfAllowed} disabled={isCooking}>
              稍后处理
            </ActionButton>
            {isFeedbackStep ? (
              <ActionButton tone="secondary" type="button" onClick={() => setActiveStepId('confirm')} disabled={isCooking}>
                返回核对
              </ActionButton>
            ) : (
              <ActionButton tone="secondary" type="button" onClick={goToFeedbackStep} disabled={isCooking || Boolean(servingsError)}>
                补充反馈
              </ActionButton>
            )}
          </FormActions>
        }
      >
        <form id={cookFinishFormId} className="recipe-cook-finish-form" noValidate onSubmit={handleSubmit}>
          <div className="recipe-cook-finish-steps" role="tablist" aria-label="完成烹饪步骤">
            {COOK_FINISH_STEPS.map((step, index) => {
              const status = getCookFinishStepStatus({
                stepId: step.id,
                completedStepIds,
                skippedStepIds,
                hasInventoryAttention,
              });
              const isActive = step.id === activeStep.id;
              const feedbackSuffix = step.id === 'feedback'
                ? (props.session.rating ? ` (${props.session.rating}★)` : ' · 选填')
                : '';
              return (
                <button
                  key={step.id}
                  className={`recipe-cook-finish-step ${isActive ? 'active' : ''} status-${status}`}
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  disabled={isCooking}
                  onClick={() => {
                    if (step.id === 'feedback' && servingsError) {
                      setServingsTouched(true);
                      return;
                    }
                    setActiveStepId(step.id);
                  }}
                >
                  <span className="recipe-cook-finish-step-num" aria-hidden="true">{index + 1}</span>
                  <span className="recipe-cook-finish-step-label">{step.label}{feedbackSuffix}</span>
                  {step.id === 'confirm' && props.cookPreview && !props.isCookPreviewLoading ? (
                    <span
                      className={`recipe-cook-finish-step-dot ${hasInventoryAttention ? 'is-warning' : 'is-ok'}`}
                      aria-hidden="true"
                    />
                  ) : null}
                </button>
              );
            })}
          </div>

          {isFeedbackStep ? renderFeedbackStep() : renderConfirmStep()}

          {props.statusMessage ? (
            <p className="recipe-cook-finish-status" role="status" aria-live="polite">
              {props.statusMessage}
            </p>
          ) : null}
        </form>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
