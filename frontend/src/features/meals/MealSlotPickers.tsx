import { useEffect, useRef } from 'react';
import type { MealType } from '../../api/types/meal';
import { MEAL_TYPE_LABELS } from '../../lib/ui';
import { getMealDateStripParts, mealDateStripLabel } from './MealComposerModel';

export const MEAL_TYPE_SEGMENT_OPTIONS: Array<{ value: MealType; label: string }> = [
  { value: 'breakfast', label: MEAL_TYPE_LABELS.breakfast },
  { value: 'lunch', label: MEAL_TYPE_LABELS.lunch },
  { value: 'dinner', label: MEAL_TYPE_LABELS.dinner },
  { value: 'snack', label: MEAL_TYPE_LABELS.snack },
];

export type MealDateStripProps = {
  open?: boolean;
  date: string;
  dateOptions: string[];
  disabled?: boolean;
  locked?: boolean;
  className?: string;
  optionClassName?: string;
  onChange: (date: string) => void;
};

export function MealDateStrip(props: MealDateStripProps) {
  const selectedDateRef = useRef<HTMLButtonElement | null>(null);
  const dateStripRef = useRef<HTMLDivElement | null>(null);
  const controlsDisabled = Boolean(props.disabled || props.locked);

  useEffect(() => {
    if (props.open === false) return;
    selectedDateRef.current?.scrollIntoView?.({ block: 'nearest', inline: 'end' });
    const scrollSelectedDate = () => {
      const strip = dateStripRef.current;
      const selected = selectedDateRef.current;
      if (!strip || !selected || strip.scrollWidth <= strip.clientWidth) return;
      const paddingRight = Number.parseFloat(window.getComputedStyle(strip).paddingRight) || 0;
      const maxScrollLeft = Math.max(0, strip.scrollWidth - strip.clientWidth);
      const targetLeft = selected.offsetLeft + selected.offsetWidth + paddingRight - strip.clientWidth;
      strip.scrollLeft = Math.min(maxScrollLeft, Math.max(0, targetLeft));
    };
    const frameId = window.requestAnimationFrame(scrollSelectedDate);
    const settleTimer = window.setTimeout(scrollSelectedDate, 180);
    return () => {
      window.cancelAnimationFrame(frameId);
      window.clearTimeout(settleTimer);
    };
  }, [props.date, props.open]);

  return (
    <div
      ref={dateStripRef}
      className={['meal-composer-date-strip', props.className].filter(Boolean).join(' ')}
      role="listbox"
      aria-label="选择日期"
      aria-disabled={props.locked || undefined}
    >
      {props.dateOptions.map((dateKey) => {
        const parts = getMealDateStripParts(dateKey);
        const label = mealDateStripLabel(dateKey);
        const isActive = props.date === dateKey;
        return (
          <button
            key={dateKey}
            ref={isActive ? selectedDateRef : undefined}
            type="button"
            role="option"
            className={[
              'meal-composer-date-option',
              props.optionClassName,
              isActive ? 'is-active' : '',
            ]
              .filter(Boolean)
              .join(' ')}
            disabled={controlsDisabled}
            aria-selected={isActive}
            onClick={() => {
              if (!controlsDisabled) {
                props.onChange(dateKey);
              }
            }}
          >
            <span>{label}</span>
            <strong>
              {parts.month}/{parts.day}
            </strong>
          </button>
        );
      })}
    </div>
  );
}

export type MealTypeSegmentProps = {
  mealType: MealType;
  disabled?: boolean;
  locked?: boolean;
  className?: string;
  segmentClassName?: string;
  onChange: (mealType: MealType) => void;
};

export function MealTypeSegment(props: MealTypeSegmentProps) {
  const controlsDisabled = Boolean(props.disabled || props.locked);

  return (
    <div
      className={['meal-composer-segments', props.className].filter(Boolean).join(' ')}
      role="radiogroup"
      aria-label="选择餐次"
      aria-disabled={props.locked || undefined}
    >
      {MEAL_TYPE_SEGMENT_OPTIONS.map((meal) => {
        const isActive = props.mealType === meal.value;
        return (
          <button
            key={meal.value}
            type="button"
            role="radio"
            aria-checked={isActive}
            className={[
              'meal-composer-segment',
              props.segmentClassName,
              isActive ? 'is-active' : '',
            ]
              .filter(Boolean)
              .join(' ')}
            disabled={controlsDisabled}
            onClick={() => {
              if (!controlsDisabled) {
                props.onChange(meal.value);
              }
            }}
          >
            {meal.label}
          </button>
        );
      })}
    </div>
  );
}
