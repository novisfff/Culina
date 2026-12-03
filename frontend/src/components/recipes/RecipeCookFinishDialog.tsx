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
  { id: 'inventory', label: '库存核对', description: '确认份量和库存扣减' },
  { id: 'meal', label: '这餐的信息', description: '选择日期和餐次' },
  { id: 'feedback', label: '本次反馈', description: '留下评分、调整和结果' },
  { id: 'summary', label: '确认完成', description: '复核本次记录内容' },
];

function addUniqueStep(items: CookFinishStepId[], stepId: CookFinishStepId) {
  return items.includes(stepId) ? items : [...items, stepId];
}

function removeStep(items: CookFinishStepId[], stepId: CookFinishStepId) {
  return items.filter((item) => item !== stepId);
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
  const [activeStepId, setActiveStepId] = useState<CookFinishStepId>('inventory');
  const [completedStepIds, setCompletedStepIds] = useState<CookFinishStepId[]>([]);
  const [skippedStepIds, setSkippedStepIds] = useState<CookFinishStepId[]>([]);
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
  const isSummaryStep = activeStep.id === 'summary';
  const previewItems = props.cookPreview?.preview_items ?? [];
  const shortages = props.cookPreview?.shortages ?? [];
  const hasInventoryAttention = shortages.length > 0 || Boolean(props.cookPreviewError);
  const hasFeedback = Boolean(props.session.rating || props.session.adjustments.trim() || props.session.resultNote.trim());
  const isCooking = Boolean(props.isCooking);
  const success = props.success ?? null;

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

  function markSkipped(stepId: CookFinishStepId) {
    setSkippedStepIds((current) => addUniqueStep(current, stepId));
    setCompletedStepIds((current) => removeStep(current, stepId));
  }

  function goNext() {
    markCompleted(activeStep.id);
    const nextStep = COOK_FINISH_STEPS[Math.min(activeStepIndex + 1, COOK_FINISH_STEPS.length - 1)];
    setActiveStepId(nextStep.id);
  }

  function skipCurrentStep() {
    if (activeStep.id !== 'feedback') return;
    markSkipped(activeStep.id);
    props.onUpdateSession({ rating: '', adjustments: '', resultNote: '' });
    const nextStep = COOK_FINISH_STEPS[Math.min(activeStepIndex + 1, COOK_FINISH_STEPS.length - 1)];
    setActiveStepId(nextStep.id);
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    if (!isSummaryStep) {
      event.preventDefault();
      goNext();
      return;
    }
    markCompleted('summary');
    props.onSubmit(event);
  }

  function renderInventoryStep() {
    return (
      <StepPanel
        title="确认库存扣减"
        description="确认本次份量后，系统会扣减现有库存；缺少的食材会保留提醒，不影响完成烹饪。"
      >
        <label className="recipe-cook-finish-field">
          <span>本次份量</span>
          <input
            className="text-input"
            type="number"
            min="1"
            step="0.5"
            value={props.session.servings}
            onChange={(event) => props.onUpdateSession({ servings: event.target.value })}
          />
        </label>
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
              <ShortageList shortages={shortages} />
            </>
          )}
        </div>
      </StepPanel>
    );
  }

  function renderMealStep() {
    const draftFoods: MealComposerFood[] = [
      {
        kind: 'existing',
        food_id: 'recipe-food',
        name: props.recipeTitle,
        servings: Number(props.session.servings) || 1,
        cover: props.recipeCover ?? null,
      },
    ];
    const candidates = props.candidates ?? [];
    const candidateMode = props.candidateMode ?? 'none';
    const selectedCandidateId = props.selectedCandidateId ?? null;
    const target = props.target ?? { kind: 'new' as const };

    return (
      <StepPanel
        title="填写这餐的信息"
        description="日期和餐次会用于本次做菜记录；完成后会自动记入用餐记录。"
      >
        <div className="form-grid compact-grid">
          <label>
            <span>日期</span>
            <input className="text-input" type="date" value={props.session.date} onChange={(event) => props.onUpdateSession({ date: event.target.value })} />
          </label>
          <label>
            <span>餐次</span>
            <DropdownSelect
              ariaLabel="选择餐次"
              placeholder="选择餐次"
              value={props.session.mealType}
              options={MEAL_TYPE_OPTIONS}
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
        <p className="subtle recipe-cook-finish-auto-record">完成后会自动记入用餐记录</p>
      </StepPanel>
    );
  }

  function renderFeedbackStep() {
    return (
      <StepPanel
        title="补充这次做菜反馈"
        description="评分和备注都不是必填；跳过后只记录完成，不留下本次反馈。"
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
          <textarea className="text-input" rows={3} value={props.session.adjustments} placeholder="例如：少放一勺油、番茄多炒 2 分钟出汁" onChange={(event) => props.onUpdateSession({ adjustments: event.target.value })} />
        </label>
        <label className="recipe-cook-finish-field">
          <span>本次结果</span>
          <textarea className="text-input" rows={3} value={props.session.resultNote} placeholder="例如：孩子很喜欢，下次可以再少一点盐" onChange={(event) => props.onUpdateSession({ resultNote: event.target.value })} />
        </label>
      </StepPanel>
    );
  }

  function renderSummaryStep() {
    return (
      <StepPanel
        title="最后确认记录内容"
        description="确认后会记录这次烹饪，扣减可用库存；缺少的食材会留作后续提醒。"
      >
        <div className="recipe-cook-finish-summary-grid">
          <article>
            <span>库存扣减</span>
            <strong>{previewItems.length > 0 ? `将扣减 ${previewItems.length} 项库存` : '没有可扣减库存'}</strong>
            <small>{shortages.length > 0 ? `${shortages.length} 项食材不足，会保留提醒` : '库存充足'}</small>
          </article>
          <article>
            <span>餐食记录</span>
            <strong>将生成 1 条餐食记录</strong>
            <small>{formatDate(props.session.date)} · {MEAL_TYPE_OPTIONS.find((item) => item.value === props.session.mealType)?.label ?? '晚餐'}</small>
          </article>
          <article>
            <span>本次反馈</span>
            <strong>{hasFeedback ? '本次反馈：已填写' : '本次反馈：未填写'}</strong>
            <small>{props.session.rating ? `${props.session.rating} 分` : '不评分'}</small>
          </article>
        </div>
        <PreviewItemsList items={previewItems} />
        <ShortageList shortages={shortages} compact />
      </StepPanel>
    );
  }

  function renderActiveStep() {
    if (activeStep.id === 'inventory') return renderInventoryStep();
    if (activeStep.id === 'meal') return renderMealStep();
    if (activeStep.id === 'feedback') return renderFeedbackStep();
    return renderSummaryStep();
  }

  const cookFinishFormId = 'recipe-cook-finish-form';
  const canSkip = activeStep.id === 'feedback';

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
        description="按步骤核对本次记录内容；暂时跳过的步骤可以稍后补充，确认前也能切回修改。"
        eyebrow="完成确认"
        busy={isCooking}
        onClose={closeIfAllowed}
        closeAriaLabel="关闭完成烹饪确认"
        className="recipe-cook-finish-modal"
        footerActions={
          <FormActions
            className="recipe-cook-finish-actions"
            primaryLabel={isSummaryStep ? '确认完成' : '下一步'}
            primaryType={isSummaryStep ? 'submit' : 'button'}
            primaryForm={isSummaryStep ? cookFinishFormId : undefined}
            primaryDisabled={isSummaryStep ? props.submitDisabled : false}
            isSubmitting={Boolean(isSummaryStep && isCooking)}
            onPrimary={isSummaryStep ? undefined : goNext}
          >
            <ActionButton tone="tertiary" type="button" onClick={closeIfAllowed} disabled={isCooking}>稍后处理</ActionButton>
            <ActionButton tone="secondary" type="button" onClick={() => setActiveStepId(COOK_FINISH_STEPS[Math.max(activeStepIndex - 1, 0)].id)} disabled={activeStepIndex <= 0 || isCooking}>
              上一步
            </ActionButton>
            {!isSummaryStep && canSkip ? (
              <ActionButton tone="secondary" type="button" onClick={skipCurrentStep} disabled={isCooking}>
                跳过此步
              </ActionButton>
            ) : null}
          </FormActions>
        }
      >
        <form id={cookFinishFormId} className="recipe-cook-finish-form" onSubmit={handleSubmit}>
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
                  onClick={() => setActiveStepId(step.id)}
                >
                  <span>{index + 1}</span>
                  <strong>{step.label}</strong>
                  <small>{getCookFinishStepStatusLabel(status)}</small>
                </button>
              );
            })}
          </div>

          <div className="recipe-cook-finish-active-step" aria-live="polite">
            <p className="recipe-cook-finish-active-meta">{activeStep.label} · {activeStep.description}</p>
            {renderActiveStep()}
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
