import { asText } from '../approvals/aiDraftValueUtils';

export const AI_MEAL_TYPE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'breakfast', label: '早餐' },
  { value: 'lunch', label: '午餐' },
  { value: 'dinner', label: '晚餐' },
  { value: 'snack', label: '加餐' },
];

export function aiMealTypeLabel(value: unknown): string {
  const text = asText(value);
  const normalized = text.replace(/^MealType\./i, '').toLowerCase();
  return AI_MEAL_TYPE_OPTIONS.find((option) => option.value === normalized)?.label ?? text;
}
