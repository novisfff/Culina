import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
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
  formatCookShortageDetail,
  getCookFinishStepStatus,
  getCookFinishStepStatusLabel,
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

const COOK_FINISH_STEPS: Array<{ id: CookFinishStepId; label: string; description: string }> = [
  { id: 'confirm', label: '库存核对', description: '确认份量、扣减与餐次记录' },
  { id: 'feedback', label: '本次反馈', description: '选填满意度、调整和结果' },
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

function PreviewItemsList(props: { items: CookRecipePreviewItem[] }) {
  if (props.items.length === 0) {
    return <p className="subtle">当前没有可扣减的库存。</p>;
  }

  return (
    <div className="recipe-cook-finish-list">
      {props.items.map((item) => (
        <article key={`${item.ingredient_id}-${item.unit}`} className="recipe-cook-preview-row">
          <div className="recipe-cook-preview-row-head">
            <h3>{item.ingredient_name}</h3>
            <span>{formatCookPreviewRequestLabel(item)}</span>
          </div>
          {item.deduction_note ? <p className="recipe-cook-preview-note">{item.deduction_note}</p> : null}
          {item.batches.length > 0 ? (
            <div className="recipe-cook-preview-batches">
              {item.batches.map((batch) => (
                <p key={batch.inventory_item_id}>
                  <strong>{formatCookQuantity(batch.quantity)} {batch.unit}</strong>
                  <span>{batch.storage_location}</span>
                  <span>{batch.expiry_date ? `到期 ${formatDate(batch.expiry_date)}` : '未填写到期日'}</span>
                </p>
              ))}
            </div>
          ) : null}
        </article>
      ))}
    </div>
  );
}

function ShortageList(props: { shortages: CookRecipeShortage[]; compact?: boolean }) {
  if (props.shortages.length === 0) return null;

  return (
    <div className={props.compact ? 'recipe-cook-finish-shortages compact' : 'recipe-cook-finish-shortages'}>
      {props.shortages.map((item) => (
        <article key={`${item.ingredient_id ?? item.ingredient_name}-${item.unit}`} className="alert-card warning">
          <h3>{item.ingredient_name}</h3>
          <p>{formatCookShortageDetail(item)}</p>
        </article>
      ))}
    </div>
  );
}

function StepPanel(props: { title: string; description: string; children: ReactNode }) {
  return (
    <section className="recipe-cook-finish-step-panel">
      <div className="recipe-cook-finish-step-copy">
        <h4>{props.title}</h4>
        <p>{props.description}</p>
      </div>
      {props.children}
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
      ? '正在核对库存…'
      : props.cookPreviewError
        ? '库存预览失败'
        : !props.cookPreview
          ? '等待库存核对'
          : previewItems.length > 0
            ? `将扣减 ${previewItems.length} 项库存`
            : '没有可扣减库存';
    const stockSummaryDetail = props.isCookPreviewLoading
      ? '核对完成后即可确认'
      : props.cookPreviewError
        ? '暂无法计算扣减'
        : !props.cookPreview
          ? '稍候自动更新'
          : shortages.length > 0
            ? `${shortages.length} 项食材不足，会保留提醒`
            : '库存充足';

    return (
      <div className="recipe-cook-finish-summary-grid">
        <article>
          <span>库存扣减</span>
          <strong>{stockSummaryTitle}</strong>
          <small>{stockSummaryDetail}</small>
        </article>
        <article>
          <span>餐食记录</span>
          <strong>{mealRecordHeadline}</strong>
          <small>{mealRecordDetail}</small>
        </article>
        <article>
          <span>本次反馈</span>
          <strong>{hasFeedback ? '已填写反馈' : '选填（可直接完成）'}</strong>
          <small>{props.session.rating ? `${props.session.rating} 分` : '不评分'}</small>
        </article>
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
      <StepPanel
        title="确认库存扣减与这餐记录"
        description="核对份量、日期和餐次后即可直接完成；缺少的食材会保留提醒，不影响完成烹饪。"
      >
        <div className="form-grid compact-grid recipe-cook-finish-meta-grid">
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
            {showServingsError ? (
              <small id="recipe-cook-servings-error" className="recipe-cook-finish-field-error" role="alert">
                {servingsError}
              </small>
            ) : null}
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
            <p className="subtle">正在计算扣减预览…</p>
          ) : props.cookPreviewError ? (
            <article className="alert-card warning">
              <h3>暂时无法预览</h3>
              <p>{props.cookPreviewError}</p>
            </article>
          ) : (
            <>
              <PreviewItemsList items={previewItems} />
              <ShortageList shortages={shortages} compact />
            </>
          )}
        </div>
        <p className="subtle recipe-cook-finish-auto-record">完成后会自动记入用餐记录</p>
      </StepPanel>
    );
  }

  function renderFeedbackStep() {
    return (
      <StepPanel
        title="补充这次做菜反馈（选填）"
        description="评分和备注都不是必填；留空也能直接确认完成。"
      >
        <div className="recipe-cook-finish-field">
          <span>满意度</span>
          <StarRatingInput
            ariaLabel="满意度"
            emptyLabel="不评分"
            value={props.session.rating}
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
      </StepPanel>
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
          description={success.message}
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
            <p role="status" aria-live="polite">{success.message}</p>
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
        description="核对库存与餐次后即可确认完成，也可以选填本次做法反馈。"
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
                  <span>{index + 1}</span>
                  <strong>{step.label}</strong>
                  <small>{getCookFinishStepStatusLabel(status)}</small>
                </button>
              );
            })}
          </div>

          <div className="recipe-cook-finish-active-step">
            <p className="recipe-cook-finish-active-meta">{activeStep.label} · {activeStep.description}</p>
            {isFeedbackStep ? renderFeedbackStep() : renderConfirmStep()}
          </div>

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
