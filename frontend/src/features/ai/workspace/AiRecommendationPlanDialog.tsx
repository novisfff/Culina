import { useEffect, useState, type FormEvent } from 'react';
import type { AiTodayRecommendationItem, CreateFoodPlanItemPayload, MealType } from '../../../api/types';
import { todayKey } from '../../../lib/date';
import { MEAL_TYPE_LABELS } from '../../../lib/ui';
import { DatePickerField, FormActions, OptionChipGroup, WorkspaceModal, WorkspaceOverlayFrame } from '../../../components/ui-kit';
import { ResultImage } from '../timeline/AiResultCards';

export type AiRecommendationPlanRequest = {
  recommendation: AiTodayRecommendationItem;
  messageId: string;
  partId: string;
  cardId: string;
  targetDate?: string | null;
  mealType?: MealType | null;
};

type Props = {
  request: AiRecommendationPlanRequest | null;
  isSubmitting: boolean;
  onClose: () => void;
  onSubmit: (payload: CreateFoodPlanItemPayload) => Promise<void>;
};

const MEAL_TYPES: MealType[] = ['breakfast', 'lunch', 'dinner', 'snack'];

export function AiRecommendationPlanDialog({ request, isSubmitting, onClose, onSubmit }: Props) {
  const [planDate, setPlanDate] = useState(todayKey());
  const [mealType, setMealType] = useState<MealType>('dinner');
  const [note, setNote] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    if (!request) return;
    setPlanDate(request.targetDate || todayKey());
    setMealType(request.mealType || 'dinner');
    setNote(`来自 AI 推荐：${request.recommendation.reason}`.slice(0, 255));
    setError('');
  }, [request]);

  if (!request) return null;
  const activeRequest = request;
  const planFormId = 'ai-recommendation-plan-form';
  const closeIfAllowed = () => {
    if (!isSubmitting) {
      onClose();
    }
  };

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const foodId = activeRequest.recommendation.foodId;
    if (!foodId) {
      setError('这条推荐还没有选定食物，暂时不能加入餐食计划。');
      return;
    }
    try {
      setError('');
      await onSubmit({
        food_id: foodId,
        plan_date: planDate,
        meal_type: mealType,
        note: note.trim(),
      });
    } catch (reason) {
      setError(reason instanceof Error && reason.message ? reason.message : '加入餐食计划失败，请稍后重试。');
    }
  }

  const mealTypeOptions = MEAL_TYPES.map((value) => ({
    value,
    label: MEAL_TYPE_LABELS[value],
    disabled: isSubmitting,
  }));

  return (
    <WorkspaceOverlayFrame
      portal
      rootClassName="ai-recommendation-plan-root"
      busy={isSubmitting}
      closeOnBackdrop={!isSubmitting}
      onClose={closeIfAllowed}
    >
      <WorkspaceModal
        title="加入餐食计划"
        description="日期和餐次已按你的提问预填，确认后会保存到家庭餐食计划。"
        eyebrow="AI 推荐"
        className="ai-recommendation-plan-modal"
        busy={isSubmitting}
        onClose={closeIfAllowed}
        footerActions={
          <FormActions
            primaryLabel="加入餐食计划"
            primaryType="submit"
            primaryForm={planFormId}
            primaryDisabled={!activeRequest.recommendation.foodId}
            isSubmitting={isSubmitting}
            secondaryLabel="取消"
            onSecondary={closeIfAllowed}
          />
        }
      >
        <form id={planFormId} className="ai-recommendation-plan-form" onSubmit={submit}>
          <div className="ai-recommendation-plan-food">
            <ResultImage
              asset={activeRequest.recommendation.image}
              alt={activeRequest.recommendation.name}
              category={activeRequest.recommendation.category ?? (activeRequest.recommendation.entityType === 'recipe' ? '家常菜' : undefined)}
            />
            <div>
              <strong>{activeRequest.recommendation.name}</strong>
              <p>{activeRequest.recommendation.reason}</p>
            </div>
          </div>

          <div className="ai-recommendation-plan-fields">
            <div className="ai-recommendation-plan-date-field">
              <span>计划日期</span>
              <DatePickerField
                ariaLabel="计划日期"
                value={planDate}
                min={todayKey()}
                allowClear={false}
                disabled={isSubmitting}
                onChange={(nextValue) => {
                  if (nextValue) setPlanDate(nextValue);
                }}
              />
            </div>
            <fieldset>
              <legend>餐次</legend>
              <OptionChipGroup
                ariaLabel="餐次"
                className="ai-recommendation-meal-options"
                value={mealType}
                options={mealTypeOptions}
                onChange={setMealType}
              />
            </fieldset>
          </div>

          <label className="ai-recommendation-plan-note">
            <span>备注</span>
            <textarea
              className="text-input ai-recommendation-plan-note-input"
              rows={2}
              maxLength={255}
              value={note}
              disabled={isSubmitting}
              onChange={(event) => setNote(event.target.value)}
            />
          </label>

          {error && <p className="form-error ai-recommendation-plan-error" role="alert">{error}</p>}
        </form>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
