import { addDateKeyDays, getWeekRange } from '../../lib/date';

const FOOD_PLAN_DATE_OPTION_COUNT = 7;
const ISO_DATE_KEY_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

export function createFoodPlanDateOptions(todayDate: string, selectedDate?: string) {
  const startDate = addDateKeyDays(todayDate, -1);
  const defaultOptions = Array.from(
    { length: FOOD_PLAN_DATE_OPTION_COUNT },
    (_, index) => addDateKeyDays(startDate, index),
  );
  if (!selectedDate || !ISO_DATE_KEY_PATTERN.test(selectedDate) || defaultOptions.includes(selectedDate)) {
    return defaultOptions;
  }
  const { start } = getWeekRange(selectedDate);
  return Array.from(
    { length: FOOD_PLAN_DATE_OPTION_COUNT },
    (_, index) => addDateKeyDays(start, index),
  );
}

export function resolveFoodPlanDate(candidate: string | undefined, todayDate: string) {
  if (!candidate || !ISO_DATE_KEY_PATTERN.test(candidate)) {
    return todayDate;
  }
  const earliestAllowed = addDateKeyDays(todayDate, -1);
  return candidate >= earliestAllowed ? candidate : todayDate;
}
