import type { FoodPlanItem, FoodType, MealLog, RecordMealPayload, UpdateMealLogPayload } from '../../api/types/meal';
import { formatDate } from '../../lib/ui';

export type MealSource = {
  label: string;
  status: 'planned' | 'manual';
  planItem?: FoodPlanItem;
};

export const MAX_MEAL_PHOTOS = 6;

export function isMealLogEnriched(meal: MealLog) {
  return Boolean(
    meal.notes.trim() ||
      meal.photos.length > 0 ||
      meal.food_entries.some((entry) => entry.rating != null)
  );
}

export function resolveMealSource(meal: MealLog, foodPlanItems: FoodPlanItem[]): MealSource {
  const planItem = foodPlanItems.find((item) => item.meal_log_id === meal.id);
  // Keep source for private tracing only; timeline UI must not display these labels.
  if (!planItem) return { label: '记录', status: 'manual' };
  return { label: `餐食计划 · ${formatDate(planItem.plan_date)}`, status: 'planned', planItem };
}

export function buildMealTitle(meal: MealLog) {
  return meal.food_entries.map((entry) => entry.food_name).filter(Boolean).join('、') || '还没有食物';
}

export function formatMealRatingValue(rating: number) {
  return `${rating.toFixed(1).replace(/\.0$/, '')} 分`;
}

export function parseMealRatingValue(value: string) {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

export function hasMeaningfulMealLogInput(args: {
  meal: MealLog;
  participants: string[];
  notes: string;
  entryRatings: Record<string, string>;
  mediaIds?: string[];
}) {
  const initialParticipants = new Set(args.meal.participant_user_ids);
  const participantsChanged =
    args.participants.length !== args.meal.participant_user_ids.length ||
    args.participants.some((memberId) => !initialParticipants.has(memberId));

  return Boolean(
    args.notes.trim() ||
      participantsChanged ||
      (args.mediaIds?.length ?? 0) > args.meal.photos.length ||
      args.meal.food_entries.some((entry) => parseMealRatingValue(args.entryRatings[entry.id] ?? '') !== null)
  );
}

export function getMealRatingSummary(meal: MealLog) {
  const ratings = meal.food_entries
    .map((entry) => entry.rating)
    .filter((rating): rating is number => typeof rating === 'number' && Number.isFinite(rating));
  if (ratings.length === 0) return meal.mood.trim();
  if (ratings.length === 1) return formatMealRatingValue(ratings[0]);
  const average = ratings.reduce((sum, rating) => sum + rating, 0) / ratings.length;
  return `${formatMealRatingValue(average)} · ${ratings.length} 项食物`;
}

export function buildMealEntryRatingDraft(meal: MealLog) {
  return Object.fromEntries(meal.food_entries.map((entry) => [entry.id, entry.rating == null ? '' : String(entry.rating)]));
}

export function mergeMealEntryRatingDraft(args: {
  meal: MealLog;
  current: Record<string, string>;
}) {
  return Object.fromEntries(
    args.meal.food_entries.map((entry) => [
      entry.id,
      Object.prototype.hasOwnProperty.call(args.current, entry.id)
        ? args.current[entry.id]
        : entry.rating == null
          ? ''
          : String(entry.rating),
    ]),
  );
}

export function buildMealEnrichmentRecordPayload(args: {
  meal: MealLog;
  clientRequestId: string;
  food:
    | { kind: 'existing'; foodId: string }
    | { kind: 'new'; clientFoodId: string; name: string; type: FoodType };
  planItem?: FoodPlanItem;
}): RecordMealPayload {
  const foodPayload = args.food.kind === 'existing'
    ? {
        entries: [{ food_id: args.food.foodId, servings: 1 }],
      }
    : {
        new_foods: [
          {
            client_food_id: args.food.clientFoodId,
            name: args.food.name,
            type: args.food.type,
          },
        ],
        entries: [{ client_food_id: args.food.clientFoodId, servings: 1 }],
      };
  return {
    client_request_id: args.clientRequestId,
    date: args.meal.date,
    meal_type: args.meal.meal_type,
    target: {
      kind: 'existing',
      meal_log_id: args.meal.id,
      expected_row_version: args.meal.row_version,
    },
    ...foodPayload,
    ...(args.planItem
      ? {
          plan_item_completions: [
            {
              food_plan_item_id: args.planItem.id,
              expected_food_plan_item_row_version: args.planItem.row_version,
            },
          ],
        }
      : {}),
  };
}

function sameParticipantSet(left: string[], right: string[]): boolean {
  const leftSet = new Set(left.map((id) => id.trim()).filter(Boolean));
  const rightSet = new Set(right.map((id) => id.trim()).filter(Boolean));
  if (leftSet.size !== rightSet.size) return false;
  for (const id of leftSet) {
    if (!rightSet.has(id)) return false;
  }
  return true;
}

export function buildUpdateMealLogPayload(args: {
  meal: MealLog;
  participants?: string[];
  notes: string;
  entryRatings: Record<string, string>;
  mediaIds?: string[];
  /** Defaults to the meal's current row_version for optimistic concurrency. */
  expectedRowVersion?: number;
}): UpdateMealLogPayload {
  const evaluatedRatings = args.meal.food_entries.map((entry) => {
    const beforeRating = typeof entry.rating === 'number' && Number.isFinite(entry.rating) ? entry.rating : null;
    const nextRating = parseMealRatingValue(args.entryRatings[entry.id] ?? '');
    return {
      id: entry.id,
      beforeRating,
      rating: nextRating,
    };
  });
  const changedFoodEntryRatings = evaluatedRatings
    .filter((entry) => entry.rating !== entry.beforeRating)
    .map(({ id, rating }) => ({ id, rating }));
  const ratedValues = evaluatedRatings
    .map((entry) => entry.rating)
    .filter((rating): rating is number => rating !== null);
  const averageRating = ratedValues.length > 0 ? ratedValues.reduce((sum, rating) => sum + rating, 0) / ratedValues.length : null;
  const participantsChanged = args.participants !== undefined
    && !sameParticipantSet(args.participants, args.meal.participant_user_ids);

  return {
    expected_row_version: args.expectedRowVersion ?? args.meal.row_version,
    ...(participantsChanged ? { participant_user_ids: args.participants } : {}),
    notes: args.notes.trim(),
    mood: averageRating == null
      ? (changedFoodEntryRatings.length > 0 ? '' : args.meal.mood)
      : formatMealRatingValue(averageRating),
    ...(changedFoodEntryRatings.length > 0 ? { food_entry_ratings: changedFoodEntryRatings } : {}),
    ...(args.mediaIds ? { media_ids: args.mediaIds } : {}),
  };
}
