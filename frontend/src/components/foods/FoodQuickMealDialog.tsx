import type { FormEvent } from 'react';
import type { Food, MealType, Recipe } from '../../api/types/food';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { calendarDaysBetweenDateKeys, parseDateKey, parseDateKeyParts, todayKey } from '../../lib/date';
import { FOOD_TYPE_LABELS, getFoodCoverAsset } from '../../lib/ui';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { FormActions, TouchStepperField, WorkspaceModal, WorkspaceOverlayFrame } from '../ui-kit';
import { MEAL_OPTIONS } from './FoodWorkspaceOptions';
import { getPrimaryFoodActionLabel, normalizeFoodType } from './FoodWorkspaceHelpers';

/**
 * Cook-confirmation dialog only (Task 15+).
 * Ordinary Food/Ingredient recording uses MealQuickRecordView + recordMeal.
 * Stock fields are intentionally absent — inventory is a separate command.
 */
export type FoodQuickMealDialogState = {
  action: 'cook' | 'eat';
  date: string;
  food: Food;
  mealType: MealType;
  recipeId?: string;
  servings?: number;
};

type FoodQuickMealDialogProps = {
  dialog: FoodQuickMealDialogState;
  dateOptions: string[];
  todayDate?: string;
  isSubmitting?: boolean;
  recipes: Recipe[];
  overlayRootClassName?: string;
  onChange: (
    patch: Partial<Pick<FoodQuickMealDialogState, 'date' | 'mealType' | 'servings'>>,
  ) => void;
  onClose: () => void;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
};

function getQuickMealDateParts(dateKey: string) {
  const { month, day } = parseDateKeyParts(dateKey);
  const date = parseDateKey(dateKey);
  return {
    day: String(day),
    month: String(month),
    weekday: new Intl.DateTimeFormat('zh-CN', { weekday: 'short' }).format(date),
  };
}

function getQuickMealDateLabel(dateKey: string, referenceToday: string, fallbackWeekday: string) {
  const diffDays = calendarDaysBetweenDateKeys(dateKey, referenceToday);
  if (diffDays === 0) return '今天';
  if (diffDays === 1) return '明天';
  if (diffDays === -1) return '昨天';
  return fallbackWeekday;
}

export function FoodQuickMealDialog(props: FoodQuickMealDialogProps) {
  const coverAsset = getFoodCoverAsset(props.dialog.food, props.recipes);
  const cover = resolveMediaUrl(coverAsset, 'card');
  const isCookAction = props.dialog.action === 'cook' && props.dialog.recipeId;
  const title = isCookAction ? '开始做这道菜' : getPrimaryFoodActionLabel(props.dialog.food);
  const description = isCookAction
    ? '确认日期、餐次和份量后开始做'
    : '确认日期和餐次后，就可以记下这一餐。';
  const isSubmitting = Boolean(props.isSubmitting);
  const quickMealFormId = 'food-workspace-quick-meal-form';
  const servings = props.dialog.servings ?? 1;

  function closeIfAllowed() {
    if (!isSubmitting) {
      props.onClose();
    }
  }

  return (
    <WorkspaceOverlayFrame
      rootClassName={props.overlayRootClassName ?? 'food-workspace-overlay-root'}
      busy={isSubmitting}
      onClose={closeIfAllowed}
      closeOnBackdrop={!isSubmitting}
    >
      <WorkspaceModal
        title={title}
        description={description}
        eyebrow="快速操作"
        className="food-quick-meal-modal"
        busy={isSubmitting}
        onClose={closeIfAllowed}
        footerActions={
          <FormActions
            className="food-quick-meal-actions"
            primaryLabel={isCookAction ? '开始做' : '记录这一餐'}
            primaryType="submit"
            primaryForm={quickMealFormId}
            isSubmitting={isSubmitting}
            secondaryLabel="取消"
            onSecondary={closeIfAllowed}
          />
        }
      >
        <form id={quickMealFormId} className="food-quick-meal-form" onSubmit={props.onSubmit}>
          <div className="food-quick-meal-hero">
            <span className="food-quick-meal-cover">
              <MediaWithPlaceholder
                src={cover}
                srcSet={buildMediaSrcSet(coverAsset)}
                sizes={buildMediaSizes('thumb')}
                alt=""
              />
            </span>
            <span className="food-quick-meal-copy">
              <strong>{props.dialog.food.name}</strong>
              <small>
                {FOOD_TYPE_LABELS[normalizeFoodType(props.dialog.food)]}
                {props.dialog.food.source_name || props.dialog.food.purchase_source
                  ? ` · ${props.dialog.food.source_name || props.dialog.food.purchase_source}`
                  : ''}
              </small>
            </span>
          </div>

          <div className="food-quick-meal-field">
            <span>日期</span>
            <div className="food-quick-meal-date-strip" role="listbox" aria-label="选择日期">
              {props.dateOptions.map((dateKey) => {
                const parts = getQuickMealDateParts(dateKey);
                const label = getQuickMealDateLabel(
                  dateKey,
                  props.todayDate ?? todayKey(),
                  parts.weekday,
                );
                return (
                  <button
                    key={dateKey}
                    type="button"
                    role="option"
                    aria-selected={props.dialog.date === dateKey}
                    className={props.dialog.date === dateKey ? 'active' : ''}
                    disabled={isSubmitting}
                    onClick={() => props.onChange({ date: dateKey })}
                  >
                    <span>{label}</span>
                    <strong>
                      {parts.month}/{parts.day}
                    </strong>
                  </button>
                );
              })}
            </div>
          </div>

          <div className="food-quick-meal-field">
            <span>餐次</span>
            <div className="food-quick-meal-segments" role="radiogroup" aria-label="选择餐次">
              {MEAL_OPTIONS.map((meal) => (
                <button
                  key={meal.value}
                  type="button"
                  role="radio"
                  aria-checked={props.dialog.mealType === meal.value}
                  className={props.dialog.mealType === meal.value ? 'active' : ''}
                  disabled={isSubmitting}
                  onClick={() => props.onChange({ mealType: meal.value })}
                >
                  {meal.label}
                </button>
              ))}
            </div>
          </div>

          {isCookAction ? (
            <div className="food-quick-meal-field eat-quick-meal-servings">
              <TouchStepperField
                label="份量"
                value={servings}
                min={0.5}
                step={0.5}
                disabled={isSubmitting}
                onChange={(nextServings) => props.onChange({ servings: nextServings })}
              />
            </div>
          ) : null}
        </form>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
