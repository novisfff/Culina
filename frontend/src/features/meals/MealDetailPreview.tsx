import type { Food, MealLog, Member } from '../../api/types/meal';
import { MediaWithPlaceholder } from '../../components/MediaPlaceholder';
import { Avatar, Badge } from '../../components/ui-kit';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { FOOD_TYPE_LABELS, MEAL_TYPE_LABELS, formatDate, formatDateTime } from '../../lib/ui';
import { MealCover } from './MealCover';
import { MealLogIcon } from './MealLogIcons';
import { buildMealTitle, getMealIconName, getMealTone } from './MealLogWorkspaceModel';

export type MealDetailPreviewProps = {
  meal: MealLog;
  foods: Food[];
  participantMembers: Member[];
  members: Member[];
  onOpenPhoto: (photoId: string) => void;
  onEditMeal?: () => void;
  testId?: string;
};

function formatRating(rating: number | null | undefined): string {
  return rating == null ? '未评分' : `★ ${rating.toFixed(1).replace(/\.0$/, '')}`;
}

function formatServings(servings: number | null | undefined): string | null {
  if (typeof servings !== 'number' || !Number.isFinite(servings) || servings <= 0) return null;
  return `${Number(servings.toFixed(1))} 份`;
}

export function formatMealDetailSubtitle(meal: MealLog): string {
  const created = new Date(meal.created_at);
  const timeText = Number.isNaN(created.getTime())
    ? ''
    : `${String(created.getHours()).padStart(2, '0')}:${String(created.getMinutes()).padStart(2, '0')}`;
  if (meal.date) {
    const dayDate = new Date(`${meal.date}T12:00:00`);
    if (!Number.isNaN(dayDate.getTime())) {
      const dateText = formatDate(`${meal.date}T12:00:00`);
      return timeText ? `${dateText} · ${timeText}` : dateText;
    }
  }
  return formatDateTime(meal.created_at);
}

export function MealDetailPreview(props: MealDetailPreviewProps) {
  const foodsById = new Map(props.foods.map((food) => [food.id, food]));
  const membersById = new Map(props.members.map((member) => [member.id, member]));
  const title = buildMealTitle(props.meal);
  const recorder = props.meal.created_by ? membersById.get(props.meal.created_by) : null;
  const coverFoods = props.meal.food_entries.map((entry) => {
    const food = foodsById.get(entry.food_id);
    return {
      id: entry.id,
      name: entry.food_name || food?.name || '未命名食物',
      cover: food?.images[0] ?? entry.food_cover ?? null,
    };
  });

  const ratedEntries = props.meal.food_entries.filter(
    (entry): entry is typeof entry & { rating: number } => typeof entry.rating === 'number',
  );
  const averageRating =
    ratedEntries.length > 0
      ? ratedEntries.reduce((sum, entry) => sum + entry.rating, 0) / ratedEntries.length
      : null;

  const hasMembers = props.participantMembers.length > 0;
  const trimmedNotes = props.meal.notes?.trim() ?? '';
  const hasNotes = Boolean(trimmedNotes);
  const hasPhotos = props.meal.photos.length > 0;
  const hasAnyEnrichment = hasMembers || hasNotes || hasPhotos;
  const hasLeftSupport = hasMembers || hasNotes;
  const supportSingleColumn = !(hasLeftSupport && hasPhotos);

  const memberNoteTitle =
    hasMembers && hasNotes ? '同行家人与备注' : hasMembers ? '同行家人' : '备注';

  const inviteContent = (
    <>
      <span className="meal-log-preview-enrich-invite-left">
        <span className="meal-log-preview-enrich-invite-icon" aria-hidden="true">
          <MealLogIcon name="note" />
        </span>
        <span className="meal-log-preview-enrich-invite-copy">
          <strong>还没有补充记录细节</strong>
          <span>可补评分、备注、同行家人与实拍照片</span>
        </span>
      </span>
      {props.onEditMeal ? (
        <span className="meal-log-preview-enrich-invite-cta" aria-hidden="true">
          去补充 ›
        </span>
      ) : null}
    </>
  );

  return (
    <div className="meal-log-preview-detail" data-testid={props.testId}>
      <section className="meal-log-preview-summary" aria-label="餐食摘要">
        <span className="meal-log-preview-cover">
          <MealCover
            alt={`餐食封面：${title}`}
            mealPhoto={props.meal.photos[0] ?? null}
            foods={coverFoods}
          />
        </span>
        <div className="meal-log-preview-summary-copy">
          <div className="meal-log-preview-pills">
            <span className={`meal-log-preview-meal-pill ${getMealTone(props.meal.meal_type)}`}>
              <span className="meal-log-icon-slot compact">
                <MealLogIcon name={getMealIconName(props.meal.meal_type)} />
              </span>
              {MEAL_TYPE_LABELS[props.meal.meal_type]}
            </span>
            {averageRating != null ? (
              <span className="meal-log-preview-avg-rating">
                ★ {averageRating.toFixed(1).replace(/\.0$/, '')}
              </span>
            ) : null}
          </div>
          <strong className="meal-log-preview-title">{title}</strong>
          <div className="meal-log-preview-meta">
            <span>{props.meal.food_entries.length} 项食物</span>
            {recorder ? (
              <>
                <i className="meal-log-preview-meta-dot" aria-hidden="true" />
                <span>{recorder.display_name} 记录</span>
              </>
            ) : null}
          </div>
        </div>
      </section>

      <section className="meal-log-preview-foods" aria-labelledby="meal-log-preview-foods-title">
        <div className="meal-log-preview-section-title">
          <strong id="meal-log-preview-foods-title">这顿吃了什么</strong>
          <span>共 {props.meal.food_entries.length} 项</span>
        </div>
        <div className="meal-log-preview-food-list">
          {props.meal.food_entries.map((entry) => {
            const food = foodsById.get(entry.food_id);
            const cover = food?.images[0] ?? entry.food_cover ?? null;
            const name = entry.food_name || food?.name || '未命名食物';
            const typeLabel = food ? FOOD_TYPE_LABELS[food.type] : '已有食物';
            const servingsLabel = formatServings(entry.servings);
            const entryNote = entry.note?.trim();
            const subline = [typeLabel, servingsLabel, entryNote].filter(Boolean).join(' · ');
            return (
              <div key={entry.id} className="meal-log-preview-food-row">
                <span className="meal-log-preview-food-media">
                  <MediaWithPlaceholder
                    src={resolveMediaUrl(cover, 'thumb')}
                    srcSet={buildMediaSrcSet(cover)}
                    sizes={buildMediaSizes('thumb')}
                    alt={name}
                    category={food?.category}
                    showLabel={false}
                  />
                </span>
                <span className="meal-log-preview-food-copy">
                  <strong>{name}</strong>
                  <small>{subline}</small>
                </span>
                <span className={`meal-log-preview-food-rating${entry.rating == null ? ' is-empty' : ''}`}>
                  {formatRating(entry.rating)}
                </span>
              </div>
            );
          })}
        </div>
      </section>

      {!hasAnyEnrichment ? (
        props.onEditMeal ? (
          <button
            type="button"
            className="meal-log-preview-enrich-invite"
            onClick={props.onEditMeal}
          >
            {inviteContent}
          </button>
        ) : (
          <div className="meal-log-preview-enrich-invite is-static">
            {inviteContent}
          </div>
        )
      ) : (
        <div
          className={
            supportSingleColumn
              ? 'meal-log-preview-support-grid is-single-col'
              : 'meal-log-preview-support-grid'
          }
        >
          {hasLeftSupport ? (
            <section className="meal-log-preview-support-section">
              <div className="meal-log-preview-section-title">
                <strong>{memberNoteTitle}</strong>
                {hasMembers ? <span>{props.participantMembers.length} 人同行</span> : null}
              </div>
              <div className="meal-log-preview-support-panel">
                {hasMembers ? (
                  <div className="meal-log-preview-members">
                    {props.participantMembers.slice(0, 8).map((member) => (
                      <span key={member.id} className="meal-log-preview-member">
                        <Avatar
                          label={member.display_name}
                          seed={member.avatar_seed}
                          imageUrl={member.avatar_image?.url}
                        />
                        {member.display_name}
                      </span>
                    ))}
                    {props.participantMembers.length > 8 ? (
                      <Badge>+{props.participantMembers.length - 8}</Badge>
                    ) : null}
                  </div>
                ) : null}
                {hasNotes ? (
                  <p className="meal-log-preview-comment">{trimmedNotes}</p>
                ) : null}
              </div>
            </section>
          ) : null}

          {hasPhotos ? (
            <section className="meal-log-preview-support-section">
              <div className="meal-log-preview-section-title">
                <strong>餐食照片</strong>
                <span>{props.meal.photos.length} 张 · 点击放大</span>
              </div>
              <div className="meal-log-preview-support-panel meal-log-preview-photo-panel">
                <div className="meal-log-photo-grid meal-log-preview-photo-grid">
                  {props.meal.photos.slice(0, 6).map((photo) => (
                    <button
                      key={photo.id}
                      className="meal-photo-open-button"
                      type="button"
                      onClick={() => props.onOpenPhoto(photo.id)}
                      aria-label={`查看餐食照片：${photo.alt || title}`}
                    >
                      <MediaWithPlaceholder
                        src={resolveMediaUrl(photo, 'card')}
                        srcSet={buildMediaSrcSet(photo)}
                        sizes={buildMediaSizes('card')}
                        alt={photo.alt || title}
                      />
                    </button>
                  ))}
                  {props.meal.photos.length > 6 ? (
                    <div className="meal-log-photo-placeholder">+{props.meal.photos.length - 6}</div>
                  ) : null}
                </div>
              </div>
            </section>
          ) : null}
        </div>
      )}
    </div>
  );
}
