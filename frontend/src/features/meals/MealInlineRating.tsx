import { useEffect, useState } from 'react';
import type { MealLog, UpdateMealLogPayload } from '../../api/types/meal';
import { ActionButton, StarRatingInput } from '../../components/ui-kit';
import {
  buildMealEntryRatingDraft,
  buildUpdateMealLogPayload,
  parseMealRatingValue,
} from './MealLogEnrichmentModel';

export type MealInlineRatingProps = {
  meal: MealLog;
  busy?: boolean;
  error?: string | null;
  onRate: (payload: UpdateMealLogPayload) => Promise<unknown>;
};

/**
 * Non-blocking per-dish rating invite for a just-recorded or selected MealLog.
 * Blank ratings create no state; no skip/debt CTA.
 */
export function MealInlineRating(props: MealInlineRatingProps) {
  const [entryRatings, setEntryRatings] = useState(() => buildMealEntryRatingDraft(props.meal));
  const [localError, setLocalError] = useState<string | null>(null);

  useEffect(() => {
    setEntryRatings(buildMealEntryRatingDraft(props.meal));
    setLocalError(null);
  }, [props.meal.id, props.meal.row_version]);

  const hasAnyRating = props.meal.food_entries.some(
    (entry) => parseMealRatingValue(entryRatings[entry.id] ?? '') != null,
  );

  async function save() {
    if (!hasAnyRating) {
      setLocalError(null);
      return;
    }
    setLocalError(null);
    try {
      const payload = buildUpdateMealLogPayload({
        meal: props.meal,
        participants: props.meal.participant_user_ids,
        notes: props.meal.notes,
        entryRatings,
      });
      await props.onRate(payload);
    } catch (reason) {
      setLocalError(reason instanceof Error ? reason.message : '评分失败，请重试');
    }
  }

  return (
    <section className="meal-inline-rating" aria-label="为这顿打分">
      <div className="meal-inline-rating-head">
        <strong>这顿怎么样？</strong>
        <small>可以现在打分，也可以直接离开</small>
      </div>
      <div className="meal-inline-rating-list">
        {props.meal.food_entries.map((entry) => (
          <div key={entry.id} className="meal-inline-rating-row">
            <strong>{entry.food_name || '未命名食物'}</strong>
            <StarRatingInput
              className="meal-inline-rating-input"
              ariaLabel="评分"
              emptyLabel=""
              value={entryRatings[entry.id] ?? ''}
              disabled={props.busy}
              onChange={(value) =>
                setEntryRatings((current) => ({ ...current, [entry.id]: value }))
              }
            />
          </div>
        ))}
      </div>
      <div className="meal-inline-rating-actions">
        <ActionButton
          tone="secondary"
          type="button"
          disabled={props.busy || !hasAnyRating}
          onClick={() => {
            void save();
          }}
        >
          保存评分
        </ActionButton>
      </div>
      {props.error || localError ? (
        <p className="meal-inline-rating-error" role="alert">{props.error || localError}</p>
      ) : null}
    </section>
  );
}
