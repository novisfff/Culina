import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import type { Food, FoodPlanItem, MealType, Recipe } from '../../api/types/food';
import {
  addDateKeyDays,
  calendarDaysBetweenDateKeys,
  parseDateKey,
  parseDateKeyParts,
  todayKey,
} from '../../lib/date';
import { isFoodPlanRecorded } from '../../lib/foodPlan';
import { formatDate, formatDateTime, getFoodCover, MEAL_TYPE_LABELS } from '../../lib/ui';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import {
  ActionButton,
  ConfirmDialog,
  FormActions,
  OperationLoadingOverlay,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../ui-kit';
import { getFoodPlanDetailFactViews } from './FoodPlanDetailModel';
import { FoodUiIcon } from './FoodWorkspacePrimitives';

export type FoodPlanDetailFormState = {
  planDate: string;
  mealType: MealType;
  note: string;
  baseRowVersion: number;
};

type Props = {
  item: FoodPlanItem;
  food: Food | null;
  recipes: Recipe[];
  form: FoodPlanDetailFormState;
  isEditing: boolean;
  isUpdatingPlan?: boolean;
  isCompleting?: boolean;
  completeDisabled?: boolean;
  recordEatenDisabled?: boolean;
  actionError?: string | null;
  /** Optional slot for candidate confirmation on non-Recipe complete (Home). */
  completeExtras?: ReactNode;
  onClose: () => void;
  onChangeForm: (form: FoodPlanDetailFormState) => void;
  onEditingChange: (isEditing: boolean) => void;
  onResetEdit: () => void;
  onReloadLatest?: () => void;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  onComplete: () => void;
  onRecordEaten?: () => void;
  onOpenMealRecord?: () => void;
  onDelete: () => void;
  resolveAssetUrl: (url: string) => string;
  overlayRootClassName?: string;
};

const MEAL_OPTIONS: Array<{ value: MealType; label: string }> = [
  { value: 'breakfast', label: '早餐' },
  { value: 'lunch', label: '午餐' },
  { value: 'dinner', label: '晚餐' },
  { value: 'snack', label: '加餐' },
];

function getDateParts(dateKey: string) {
  const { month, day } = parseDateKeyParts(dateKey);
  const date = parseDateKey(dateKey);
  return {
    day: String(day),
    month: String(month),
    weekday: new Intl.DateTimeFormat('zh-CN', { weekday: 'short' }).format(date),
  };
}

function getPlanDateOptionLabel(dateKey: string, todayDate: string, fallbackWeekday: string) {
  const diffDays = calendarDaysBetweenDateKeys(dateKey, todayDate);
  if (diffDays === 0) return '今天';
  if (diffDays === 1) return '明天';
  if (diffDays === -1) return '昨天';
  return fallbackWeekday;
}

export function FoodPlanDetailModal(props: Props) {
  const todayDate = todayKey();
  const baseDateOptions = Array.from({ length: 7 }, (_, index) => addDateKeyDays(todayDate, index));
  const planDateOptions = props.form.planDate && !baseDateOptions.includes(props.form.planDate)
    ? [props.form.planDate, ...baseDateOptions].sort((left, right) => left.localeCompare(right))
    : baseDateOptions;
  const cover = props.food ? getFoodCover(props.food, props.recipes) : undefined;
  const planDetailFormId = 'food-plan-detail-form';
  const facts = getFoodPlanDetailFactViews(props.food, props.recipes, todayDate);
  const trimmedNote = (props.item.note ?? '').trim();
  const isBusy = Boolean(props.isUpdatingPlan || props.isCompleting);
  const isRecorded = isFoodPlanRecorded(props.item);
  const hasDirectRecord = Boolean(!isRecorded && props.item.recipe_id && props.onRecordEaten);
  const hasStaleEditDraft = Boolean(
    props.isEditing && props.form.baseRowVersion !== props.item.row_version,
  );
  const [confirmingDelete, setConfirmingDelete] = useState(false);

  useEffect(() => {
    setConfirmingDelete(false);
  }, [props.item.id, isRecorded]);

  function closeIfAllowed() {
    if (!isBusy && !confirmingDelete) {
      props.onClose();
    }
  }

  function requestDeleteConfirmation() {
    if (!isBusy && !isRecorded && !hasStaleEditDraft) {
      setConfirmingDelete(true);
    }
  }

  const primaryViewLabel = isRecorded ? (
    <>
      <span>餐食记录</span>
      <FoodUiIcon name="arrowRight" className="food-plan-detail-action-icon" />
    </>
  ) : props.item.recipe_id ? (
    <>
      <FoodUiIcon name="play" className="food-plan-detail-action-icon" />
      <span>开始做</span>
    </>
  ) : (
    <>
      <FoodUiIcon name="check" className="food-plan-detail-action-icon" />
      <span>记录这餐</span>
    </>
  );

  const footerActions = props.isEditing ? (
    <FormActions
      className="recipe-plan-detail-actions is-editing"
      primaryLabel="保存修改"
      primaryType="submit"
      primaryForm={planDetailFormId}
      primaryPlacement="before-extra"
      primaryDisabled={isBusy || isRecorded || hasStaleEditDraft}
      isSubmitting={Boolean(props.isUpdatingPlan)}
    >
      <ActionButton
        tone="secondary"
        type="button"
        className="food-plan-detail-action-cancel"
        onClick={props.onResetEdit}
        disabled={isBusy}
      >
        取消修改
      </ActionButton>
      {!isRecorded ? (
        <div className="food-plan-detail-manage-group is-single">
          <ActionButton
            tone="tertiary"
            type="button"
            className="ui-form-actions-danger food-plan-detail-action-delete"
            onClick={requestDeleteConfirmation}
            disabled={isBusy || hasStaleEditDraft}
          >
            <FoodUiIcon name="trash" className="food-plan-detail-action-icon" />
            <span>删除</span>
          </ActionButton>
        </div>
      ) : null}
    </FormActions>
  ) : (
    <FormActions
      className={[
        'recipe-plan-detail-actions',
        isRecorded ? 'is-recorded' : props.item.recipe_id ? 'is-recipe' : 'is-standard',
        hasDirectRecord ? 'has-direct-record' : '',
      ].filter(Boolean).join(' ')}
      primaryLabel={primaryViewLabel}
      primaryPlacement="before-extra"
      primaryDisabled={Boolean(
        isBusy || (isRecorded ? !props.item.meal_log_id : props.completeDisabled),
      )}
      isSubmitting={Boolean(props.isCompleting)}
      onPrimary={isRecorded ? props.onOpenMealRecord : props.onComplete}
    >
      {hasDirectRecord ? (
        <ActionButton
          tone="secondary"
          type="button"
          className="food-plan-detail-action-direct"
          onClick={props.onRecordEaten}
          disabled={Boolean(isBusy || props.recordEatenDisabled)}
        >
          <FoodUiIcon name="check" className="food-plan-detail-action-icon" />
          <span>直接记录这餐</span>
        </ActionButton>
      ) : null}
      {!isRecorded ? (
        <div
          className={[
            'food-plan-detail-manage-group',
            hasDirectRecord ? 'is-segmented' : '',
          ].filter(Boolean).join(' ')}
        >
          <ActionButton
            tone="secondary"
            type="button"
            className="food-plan-detail-action-edit"
            onClick={() => props.onEditingChange(true)}
            disabled={isBusy}
          >
            <FoodUiIcon name="edit" className="food-plan-detail-action-icon" />
            <span>修改</span>
          </ActionButton>
          <ActionButton
            tone="tertiary"
            type="button"
            className="ui-form-actions-danger food-plan-detail-action-delete"
            onClick={requestDeleteConfirmation}
            disabled={isBusy}
          >
            <FoodUiIcon name="trash" className="food-plan-detail-action-icon" />
            <span>删除</span>
          </ActionButton>
        </div>
      ) : null}
    </FormActions>
  );

  const footerInfo = isRecorded ? (
    <span className="food-plan-detail-footer-recorded-hint">
      <FoodUiIcon name="check" className="food-plan-detail-action-icon" />
      <span>已关联家庭餐食记录</span>
    </span>
  ) : undefined;

  return (
    <>
    <WorkspaceOverlayFrame
      rootClassName={props.overlayRootClassName}
      onClose={closeIfAllowed}
      closeOnBackdrop={!isBusy && !confirmingDelete}
      busy={isBusy}
    >
      <WorkspaceModal
        title="这餐安排"
        description={`${formatDate(props.item.plan_date)} · ${MEAL_TYPE_LABELS[props.item.meal_type]}${isRecorded ? ' · 已记录' : ''}`}
        eyebrow="餐食计划详情"
        onClose={closeIfAllowed}
        busy={isBusy}
        className="recipe-plan-detail-modal food-plan-detail-modal"
        footerInfo={footerInfo}
        footerActions={footerActions}
      >
        <form
          id={planDetailFormId}
          className={[
            'recipe-plan-detail-form',
            'ui-operation-loading-host',
            isBusy ? 'is-busy' : '',
          ].filter(Boolean).join(' ')}
          aria-busy={isBusy}
          onSubmit={props.onSubmit}
        >
          <OperationLoadingOverlay
            active={isBusy}
            title={props.isCompleting ? '正在准备这餐' : '正在保存餐食计划变更'}
          />
          <section className={cover ? 'food-plan-detail-hero' : 'food-plan-detail-hero is-fallback'}>
            <div className="recipe-plan-detail-cover">
              {cover ? (
                <MediaWithPlaceholder
                  src={props.resolveAssetUrl(cover)}
                  alt={props.item.food_name}
                  loading="eager"
                />
              ) : (
                <div className="food-plan-detail-cover-fallback" aria-hidden="true">
                  <span className="food-plan-detail-cover-fallback-icon">
                    <FoodUiIcon name={props.item.recipe_id ? 'cloche' : 'bowl'} />
                  </span>
                </div>
              )}
            </div>
            <div className="recipe-plan-detail-summary">
              <span className={isRecorded ? 'badge tone-ready' : 'badge tone-plan'}>
                {isRecorded ? (
                  <FoodUiIcon name="check" className="food-plan-detail-status-icon" />
                ) : (
                  <span className="food-plan-detail-status-dot" aria-hidden="true" />
                )}
                <span>{isRecorded ? '已记录' : '计划中'}</span>
              </span>
              <strong>{props.item.food_name}</strong>
            </div>
          </section>

          {isRecorded && props.item.meal_log_id ? (
            <section className="food-plan-detail-record-summary">
              <span className="food-plan-detail-record-check" aria-hidden="true">
                <FoodUiIcon name="check" />
              </span>
              <div>
                <strong>已关联餐食记录</strong>
                <span>
                  {props.item.completed_at
                    ? `记录于 ${formatDateTime(props.item.completed_at)} · 可查看这餐详情`
                    : '已记录这餐，可查看这餐详情'}
                </span>
              </div>
            </section>
          ) : null}

          {!props.isEditing && trimmedNote ? (
            <section className="food-plan-detail-note" aria-label="本餐备注">
              <span className="food-plan-detail-note-icon" aria-hidden="true">
                <FoodUiIcon name="clipboard" />
              </span>
              <div className="food-plan-detail-note-body">
                <span className="food-plan-detail-note-label">本餐备注</span>
                <p>{trimmedNote}</p>
              </div>
            </section>
          ) : null}

          {facts.length > 0 && (
            <dl className="food-plan-detail-facts" data-fact-count={facts.length}>
              {facts.map((fact) => (
                <div key={fact.label} className="food-plan-detail-fact">
                  <dt>
                    <FoodUiIcon name={fact.icon} className="food-plan-detail-fact-icon" />
                    <span>{fact.label}</span>
                  </dt>
                  <dd className={fact.muted ? 'is-muted' : undefined}>
                    {fact.badgeTone ? (
                      <span className={`food-plan-detail-fact-pill tone-${fact.badgeTone}`}>
                        {fact.badgeTone === 'success' ? (
                          <FoodUiIcon name="check" className="food-plan-detail-fact-pill-icon" />
                        ) : null}
                        <span>{fact.value}</span>
                      </span>
                    ) : (
                      <span>{fact.value}</span>
                    )}
                    {fact.subvalue ? (
                      <span className="food-plan-detail-fact-sub">· {fact.subvalue}</span>
                    ) : null}
                  </dd>
                </div>
              ))}
            </dl>
          )}

          {props.actionError ? (
            <p className="food-plan-detail-action-error" role="alert">
              {props.actionError}
            </p>
          ) : null}

          {!props.isEditing && props.completeExtras ? props.completeExtras : null}

          {props.isEditing && (
            <>
              {hasStaleEditDraft ? (
                <div className="food-plan-detail-stale-notice" role="status">
                  <div>
                    <strong>这项计划已被家人更新</strong>
                    <p>
                      最新安排：{formatDate(props.item.plan_date)} · {MEAL_TYPE_LABELS[props.item.meal_type]}
                      {(props.item.note ?? '').trim() ? ` · ${(props.item.note ?? '').trim()}` : ''}。
                      请先载入最新计划，再核对并保存修改。
                    </p>
                  </div>
                  {props.onReloadLatest ? (
                    <ActionButton
                      tone="secondary"
                      size="compact"
                      type="button"
                      onClick={props.onReloadLatest}
                      disabled={isBusy}
                    >
                      载入最新计划
                    </ActionButton>
                  ) : null}
                </div>
              ) : null}
              <div className="food-plan-detail-edit-panel">
                <div className="recipe-plan-form-row">
                  <label className="recipe-plan-date-field">
                    <span>计划日期</span>
                    <div className="recipe-plan-date-strip" role="radiogroup" aria-label="计划日期">
                      {planDateOptions.map((date) => {
                        const dateParts = getDateParts(date);
                        return (
                          <button
                            key={date}
                            type="button"
                            className={props.form.planDate === date ? 'active' : ''}
                            aria-pressed={props.form.planDate === date}
                            disabled={isBusy || isRecorded}
                            onClick={() => props.onChangeForm({ ...props.form, planDate: date })}
                          >
                            <span>{getPlanDateOptionLabel(date, todayDate, dateParts.weekday)}</span>
                            <strong>{dateParts.month}/{dateParts.day}</strong>
                          </button>
                        );
                      })}
                    </div>
                  </label>
                  <label className="recipe-plan-meal-field">
                    <span>餐次</span>
                    <div className="recipe-plan-meal-segment" role="radiogroup" aria-label="餐次">
                      {MEAL_OPTIONS.map((item) => (
                        <button
                          key={item.value}
                          type="button"
                          className={props.form.mealType === item.value ? 'active' : ''}
                          aria-pressed={props.form.mealType === item.value}
                          disabled={isBusy || isRecorded}
                          onClick={() => props.onChangeForm({ ...props.form, mealType: item.value })}
                        >
                          {item.label}
                        </button>
                      ))}
                    </div>
                  </label>
                </div>
                <label className="recipe-plan-note-field">
                  <span>备注</span>
                  <input
                    className="text-input"
                    value={props.form.note}
                    placeholder="比如：少油、提前解冻、留一份便当"
                    onChange={(event) => props.onChangeForm({ ...props.form, note: event.target.value })}
                    disabled={isBusy || isRecorded}
                  />
                </label>
              </div>
            </>
          )}
        </form>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
    <ConfirmDialog
      open={confirmingDelete}
      historyBackEntry={true}
      title="删除这条餐食安排"
      description={`将从 ${formatDate(props.item.plan_date)} ${MEAL_TYPE_LABELS[props.item.meal_type]} 移除「${props.item.food_name}」。删除后无法恢复，但不会影响已记录的餐食历史。`}
      confirmLabel="确认删除"
      cancelLabel="取消"
      tone="danger"
      isSubmitting={isBusy}
      rootClassName={props.overlayRootClassName}
      onCancel={() => {
        if (!isBusy) setConfirmingDelete(false);
      }}
      onClose={() => {
        if (!isBusy) setConfirmingDelete(false);
      }}
      onConfirm={() => {
        setConfirmingDelete(false);
        props.onDelete();
      }}
    />
    </>
  );
}
