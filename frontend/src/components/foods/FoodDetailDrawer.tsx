import { useEffect, useState } from 'react';
import type { Food, MealType, Recipe, MediaAsset } from '../../api/types/food';
import type { MealLog } from '../../api/types/meal';
import { isApiError } from '../../api/request';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { FOOD_TYPE_LABELS, MEAL_TYPE_LABELS, formatDate } from '../../lib/ui';
import { normalizeMultilineText, parseStructuredNote } from '../../lib/noteText';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import type { RecipeCardViewModel } from '../recipes/workspaceModel';
import { ActionButton, Badge, FormActions, WorkspaceDrawer, WorkspaceOverlayFrame } from '../ui-kit';
import type { FoodInventoryConfirmationView } from './FoodWorkspaceHelpers';
import { FoodIconName, FoodUiIcon } from './FoodWorkspacePrimitives';

type FoodFactRow = {
  label: string;
  value: string;
};

type FoodStatusView = {
  label: string;
  detail: string;
  tone: string;
};

type FoodRelationView = {
  linkedRecipeCard: RecipeCardViewModel | null;
  lastMealLog: MealLog | null;
  relationFacts: FoodFactRow[];
  shortagePreview: string[];
  summary: string;
  detail: string;
};

type FoodMealHistoryItem = {
  log: MealLog;
  entry: MealLog['food_entries'][number] | undefined;
};

type MealOption = {
  value: MealType;
  label: string;
};

type Props = {
  food: Food;
  audienceText: string;
  cover?: string | null;
  coverAsset?: MediaAsset | null;
  detailMealOptions: MealOption[];
  expiry: string | null;
  factRows: FoodFactRow[];
  history: FoodMealHistoryItem[];
  inventoryConfirmation: FoodInventoryConfirmationView | null;
  isOutsideFood: boolean;
  isQuickAdding?: boolean;
  isReadyLikeFood: boolean;
  normalizedType: Exclude<Food['type'], 'packaged'>;
  recipe: Recipe | null;
  relation: FoodRelationView;
  status: FoodStatusView;
  usage: { count: number; last: string | null };
  getDefaultMealType: (food: Food) => MealType;
  getPrimaryFoodActionLabel: (food: Food) => string;
  getRepurchaseLabel: (food: Food) => string;
  getSecondaryFoodActionLabel: (food: Food) => string;
  getSceneTags: (food: Food) => string[];
  onClose: () => void;
  onOpenPlanDialog: (food: Food) => void;
  onStartCook: (recipeId: string) => void;
  onEditRecipe: (food: Food) => void;
  onQuickAdd: (food: Food, mealType: MealType) => void;
  onEdit: (food: Food) => void;
  onArchive?: (food: Food) => Promise<unknown> | void;
  onRestore?: (food: Food) => Promise<unknown> | void;
  onRevertCookLog?: (cookLogId: string) => Promise<unknown> | void;
  isArchiving?: boolean;
  isRevertingCookLog?: boolean;
  isRestoreLoading?: boolean;
  restoreUnavailableMessage?: string | null;
  resolveAssetUrl: (url: string) => string;
  overlayRootClassName?: string;
};

const PERMANENT_COOK_REVERT_BLOCK_CODES = new Set([
  'recipe_cook_revert_expired',
  'recipe_cook_not_revertible',
  'recipe_cook_revert_forbidden',
  'recipe_cook_log_not_found',
  'recipe_cook_inventory_changed',
  'recipe_cook_target_changed',
]);

function extractCookRevertErrorCode(reason: unknown): string | null {
  if (!isApiError(reason) || !reason.payload || typeof reason.payload !== 'object') {
    return null;
  }
  const payload = reason.payload as { detail?: unknown; code?: unknown };
  if (typeof payload.code === 'string' && payload.code.trim()) {
    return payload.code.trim();
  }
  if (payload.detail && typeof payload.detail === 'object') {
    const detail = payload.detail as { code?: unknown };
    if (typeof detail.code === 'string' && detail.code.trim()) {
      return detail.code.trim();
    }
  }
  return null;
}


function getFactIcon(label: string): FoodIconName {
  if (label.includes('菜谱')) return 'bookOpen';
  if (label.includes('复吃') || label.includes('复购') || label.includes('再吃') || label.includes('再次选择') || label.includes('吃过')) return 'refresh';
  if (label.includes('餐别')) return 'bowl';
  if (label.includes('价格') || label.includes('人均')) return 'receipt';
  if (label.includes('库存')) return 'clipboard';
  if (label.includes('到期')) return 'calendar';
  if (label.includes('渠道') || label.includes('店铺') || label.includes('餐厅') || label.includes('来源')) return 'home';
  if (label.includes('场景')) return 'tag';
  return 'star';
}

function getFactTone(label: string, value: string): 'warning' | 'success' | 'danger' | 'neutral' {
  const trimmed = value.trim();
  if (
    !trimmed
    || trimmed.startsWith('未填写')
    || trimmed === '待完善'
    || trimmed === '需要完善'
    || trimmed === '未设置'
    || trimmed === '还没有设置'
    || trimmed === '未记录'
    || trimmed === '还没有记录'
    || trimmed === '待补充'
    || trimmed === '尚未记录'
    || trimmed === '未评分'
    || trimmed === '还没有选择'
  ) {
    return 'warning';
  }
  if (label.includes('到期')) {
    if (trimmed.includes('已过期') || trimmed === '今天到期') return 'danger';
    if (trimmed.includes('天后到期') || trimmed.includes('临期')) return 'warning';
    return 'success';
  }
  if (trimmed === '已完善' || trimmed === '库存充足' || trimmed === '已有' || trimmed === '正常') return 'success';
  return 'neutral';
}

export function FoodDetailDrawer(props: Props) {
  const [archiveError, setArchiveError] = useState<string | null>(null);
  const [isArchivePending, setIsArchivePending] = useState(false);
  const [notesExpanded, setNotesExpanded] = useState(false);
  const [revertError, setRevertError] = useState<string | null>(null);
  const [revertNotice, setRevertNotice] = useState<string | null>(null);
  const [revertingCookLogId, setRevertingCookLogId] = useState<string | null>(null);
  const [blockedCookLogIds, setBlockedCookLogIds] = useState<Record<string, boolean>>({});
  const [nowMs, setNowMs] = useState(() => Date.now());

  const recipeCookLogs = props.recipe?.cook_logs ?? [];
  const hasServerRevertibleCook = recipeCookLogs.some((log) => Boolean(log.can_revert && log.revertible_until));

  useEffect(() => {
    setArchiveError(null);
    setIsArchivePending(false);
    setNotesExpanded(false);
    setRevertError(null);
    setRevertNotice(null);
    setRevertingCookLogId(null);
  }, [props.food.id]);

  useEffect(() => {
    if (!hasServerRevertibleCook) return;
    const timer = window.setInterval(() => setNowMs(Date.now()), 15_000);
    return () => window.clearInterval(timer);
  }, [hasServerRevertibleCook]);

  const revertibleCookLog = props.onRevertCookLog
    ? recipeCookLogs.find((log) => {
        if (log.status === 'reverted' || !log.can_revert || blockedCookLogIds[log.id]) return false;
        const deadlineMs = log.revertible_until ? Date.parse(log.revertible_until) : Number.NaN;
        return !Number.isNaN(deadlineMs) && deadlineMs >= nowMs;
      }) ?? null
    : null;

  const linkedRecipeCard = props.relation.linkedRecipeCard;
  const isLinkedAvailabilityKnown = linkedRecipeCard ? (linkedRecipeCard.availabilityKnown ?? true) : false;
  const isLinkedRecipeReady = isLinkedAvailabilityKnown && linkedRecipeCard?.availability === 'ready';
  const coverUrl = resolveMediaUrl(props.coverAsset, 'large') ?? (props.cover ? props.resolveAssetUrl(props.cover) : undefined);
  const showRelationPanel = !props.isOutsideFood && !props.isReadyLikeFood && !props.recipe;
  const isArchived = Boolean(props.food.archived_at);
  const canStartCook = !isArchived && props.normalizedType === 'selfMade' && Boolean(props.food.recipe_id);
  const isArchiveBusy = Boolean(props.isArchiving || isArchivePending);
  const isRevertBusy = Boolean(props.isRevertingCookLog || revertingCookLogId);
  const isBusy = Boolean(props.isQuickAdding || isArchiveBusy || isRevertBusy);
  const canRestoreFood = Boolean(props.onRestore && isArchived);

  function extractError(reason: unknown, fallback: string): string {
    if (isApiError(reason) && reason.detail) return reason.detail;
    if (reason instanceof Error && reason.message.trim()) return reason.message;
    return fallback;
  }

  async function handleRevertCookLog(cookLogId: string) {
    if (!props.onRevertCookLog || isRevertBusy) return;
    setRevertError(null);
    setRevertNotice(null);
    setRevertingCookLogId(cookLogId);
    try {
      await props.onRevertCookLog(cookLogId);
      setRevertNotice('已撤销本次做菜，库存扣减、餐食记录与关联计划已还原。');
    } catch (reason) {
      const code = extractCookRevertErrorCode(reason);
      if (code && PERMANENT_COOK_REVERT_BLOCK_CODES.has(code)) {
        setBlockedCookLogIds((current) => ({ ...current, [cookLogId]: true }));
      }
      setRevertError(extractError(reason, '撤销做菜失败，请刷新后重试。'));
    } finally {
      setRevertingCookLogId(null);
    }
  }

  async function handleRestore() {
    if (!props.onRestore || isArchiveBusy) return;
    setArchiveError(null);
    setIsArchivePending(true);
    try {
      await props.onRestore(props.food);
    } catch (reason) {
      setArchiveError(extractError(reason, '恢复食物失败，请刷新后重试。'));
    } finally {
      setIsArchivePending(false);
    }
  }

  function closeIfAllowed() {
    if (!isBusy) {
      props.onClose();
    }
  }

  const footerActions = isArchived ? (
    <FormActions
      className="food-detail-actions food-detail-actions-footer"
      primaryPlacement="before-extra"
      primaryLabel={
        props.isRestoreLoading
          ? '加载关联做法中…'
          : canRestoreFood
            ? '恢复食物'
            : '关闭'
      }
      primaryDisabled={isBusy || Boolean(props.isRestoreLoading)}
      isSubmitting={isArchiveBusy}
      onPrimary={() => {
        if (props.isRestoreLoading) return;
        if (canRestoreFood) {
          void handleRestore();
          return;
        }
        props.onClose();
      }}
    />
  ) : (
    <FormActions
      className="food-detail-actions food-detail-actions-footer"
      primaryPlacement="before-extra"
      primaryLabel={canStartCook ? '开始做' : props.getPrimaryFoodActionLabel(props.food)}
      primaryDisabled={isBusy}
      isSubmitting={isBusy}
      onPrimary={() => {
        if (canStartCook && props.food.recipe_id) {
          props.onStartCook(props.food.recipe_id);
          return;
        }
        props.onQuickAdd(props.food, props.getDefaultMealType(props.food));
      }}
    >
      <ActionButton tone="secondary" type="button" onClick={() => props.onEdit(props.food)} disabled={isBusy}>
        {props.getSecondaryFoodActionLabel(props.food)}
      </ActionButton>
      <ActionButton tone="secondary" type="button" onClick={() => props.onOpenPlanDialog(props.food)} disabled={isBusy}>
        加入餐食计划
      </ActionButton>
    </FormActions>
  );

  const outsidePlatform = props.food.purchase_source?.trim() || '';
  const showDistinctOutsidePlatform = Boolean(
    outsidePlatform && outsidePlatform !== (props.food.source_name?.trim() || ''),
  );
  const expiryToneValue = props.expiry ?? (props.food.expiry_date ? `${formatDate(props.food.expiry_date)} 到期` : '未填写到期日');

  const normalizedRoutineNote = normalizeMultilineText(props.food.routine_note);
  const normalizedNotes = normalizeMultilineText(props.food.notes);
  const isShortSingleLine = (text: string) => Boolean(text) && !text.includes('\n') && text.length <= 42 && !/https?:\/\//i.test(text);
  const hasShortRoutineNote = isShortSingleLine(normalizedRoutineNote);
  const hasShortNotesOnly = !normalizedRoutineNote && isShortSingleLine(normalizedNotes);
  const sceneSummary = props.getSceneTags(props.food).join('、') || props.food.scene.trim();
  const mealSummary = props.food.suitable_meal_types.length > 0
    ? `适合${props.food.suitable_meal_types.map((meal) => MEAL_TYPE_LABELS[meal]).join('、')}`
    : '';
  const compactMetaSummary = [sceneSummary, mealSummary].filter(Boolean).join(' · ');

  const bodyNoteRaw = (() => {
    if (normalizedNotes && normalizedNotes !== normalizedRoutineNote) {
      if (!normalizedRoutineNote && hasShortNotesOnly) return '';
      if (normalizedRoutineNote && !hasShortRoutineNote) {
        return `${normalizedRoutineNote}\n${normalizedNotes}`;
      }
      return normalizedNotes;
    }
    if (normalizedRoutineNote && !hasShortRoutineNote) {
      return normalizedRoutineNote;
    }
    return '';
  })();

  const parsedDetailNote = parseStructuredNote(bodyNoteRaw);
  const drawerDescription = hasShortRoutineNote
    ? normalizedRoutineNote
    : hasShortNotesOnly
      ? normalizedNotes
      : compactMetaSummary || (parsedDetailNote.blocks.length > 0 ? '查看下方备注与说明' : '这份食物还没有备注。');
  const noteSectionTitle = props.normalizedType === 'selfMade' ? '做法备注与心得' : '食物备注';
  const noteMetaParts = [
    parsedDetailNote.numberedCount > 0 ? `${parsedDetailNote.numberedCount} 条要点` : '',
    parsedDetailNote.hasSourceLink ? '含来源' : '',
  ].filter(Boolean);
  const isNotesCollapsed = parsedDetailNote.isLong && !notesExpanded;

  return (
    <WorkspaceOverlayFrame
      rootClassName={props.overlayRootClassName}
      busy={isBusy}
      onClose={closeIfAllowed}
      closeOnBackdrop={!isBusy}
    >
      <WorkspaceDrawer
        eyebrow={FOOD_TYPE_LABELS[props.normalizedType]}
        title={props.food.name}
        description={drawerDescription}
        className="food-detail-drawer"
        busy={isBusy}
        onClose={closeIfAllowed}
        footerActions={footerActions}
      >
        <div className="food-detail-hero">
          <div className="food-detail-cover">
            <MediaWithPlaceholder
              src={coverUrl}
              srcSet={buildMediaSrcSet(props.coverAsset)}
              sizes={buildMediaSizes('hero')}
              fallbackSrc={resolveMediaUrl(props.coverAsset, 'original')}
              loading="eager"
              alt={props.food.name}
            />
          </div>
          <div className="food-detail-status-row">
            <div className="food-detail-status-tags">
              <span className={`food-card-status tone-${props.status.tone}`}>
                <strong>{props.status.label}</strong>
                <small>{props.status.detail}</small>
              </span>
              {props.inventoryConfirmation ? (
                <span
                  className={`food-detail-inventory-confirmation is-${props.inventoryConfirmation.confirmationTone}`}
                  title={
                    props.inventoryConfirmation.lastConfirmedAt
                      ? `上次确认 ${props.inventoryConfirmation.lastConfirmedAt.slice(0, 10)}`
                      : '还没有确认成品库存情况'
                  }
                >
                  {props.inventoryConfirmation.confirmationLabel}
                </span>
              ) : null}
            </div>
            <div className="food-detail-status-side">
              <Badge>{isArchived ? '已归档' : props.food.favorite ? '已收藏' : props.getRepurchaseLabel(props.food)}</Badge>
            </div>
          </div>
        </div>
        {archiveError || (isArchived && props.restoreUnavailableMessage) ? (
          <div className="food-detail-archive-error" role="alert">
            <span>{archiveError ?? props.restoreUnavailableMessage}</span>
          </div>
        ) : null}

        {parsedDetailNote.blocks.length > 0 ? (
          <section className="food-detail-section food-detail-notes-section">
            <div className="food-detail-section-head">
              <h4>{noteSectionTitle}</h4>
              {noteMetaParts.length > 0 ? <span>{noteMetaParts.join(' · ')}</span> : null}
            </div>
            <div className={`food-detail-notes-body${isNotesCollapsed ? ' is-collapsed' : ''}`}>
              <div className="food-detail-notes-list">
                {parsedDetailNote.blocks.map((block, index) => {
                  if (block.kind === 'numbered') {
                    return (
                      <p key={`note-${index}`} className="food-detail-note-item">
                        <span className="food-detail-note-index" aria-hidden="true">{block.index}</span>
                        <span className="food-detail-note-copy">
                          {block.heading ? <strong>{block.heading}：</strong> : null}
                          {block.text}
                          {block.url ? (
                            <>
                              {' '}
                              <a
                                className="food-detail-note-link"
                                href={block.url}
                                target="_blank"
                                rel="noopener noreferrer"
                              >
                                {block.url}
                              </a>
                            </>
                          ) : null}
                        </span>
                      </p>
                    );
                  }
                  if (block.kind === 'source') {
                    return (
                      <div key={`note-${index}`} className="food-detail-note-source">
                        {block.text ? <span>{block.text}</span> : null}
                        {block.url ? (
                          <a
                            className="food-detail-note-link"
                            href={block.url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            {block.url} ↗
                          </a>
                        ) : null}
                      </div>
                    );
                  }
                  return (
                    <p key={`note-${index}`} className="food-detail-note-paragraph">
                      {block.text}
                      {block.url ? (
                        <>
                          {' '}
                          <a
                            className="food-detail-note-link"
                            href={block.url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            {block.url}
                          </a>
                        </>
                      ) : null}
                    </p>
                  );
                })}
              </div>
              {parsedDetailNote.isLong ? (
                <button
                  type="button"
                  className="food-detail-notes-toggle"
                  aria-expanded={notesExpanded}
                  onClick={() => setNotesExpanded((current) => !current)}
                >
                  {notesExpanded ? '收起备注 ▴' : '展开全部备注 ▾'}
                </button>
              ) : null}
            </div>
          </section>
        ) : null}

        <section className="food-detail-section">
          <div className="food-detail-section-head">
            <h4>关键信息</h4>
            <span>{props.audienceText}</span>
          </div>
          <div className="food-fact-grid">
            {props.factRows.map((row) => (
              <div key={row.label} className="food-fact-item">
                <div className={`food-fact-icon-wrapper tone-${getFactTone(row.label, row.value)}`}>
                  <FoodUiIcon name={getFactIcon(row.label)} className="food-fact-icon" />
                </div>
                <div className="food-fact-info">
                  <span className="food-fact-label">{row.label}</span>
                  <strong className="food-fact-value">{row.value}</strong>
                </div>
              </div>
            ))}
            {!props.factRows.some((row) => row.label === '餐别' || row.label === '适合餐别') && (
              <div className="food-fact-item">
                <div className={`food-fact-icon-wrapper tone-${getFactTone('适合餐别', props.food.suitable_meal_types.length > 0 ? '正常' : '未设置')}`}>
                  <FoodUiIcon name="bowl" className="food-fact-icon" />
                </div>
                <div className="food-fact-info">
                  <span className="food-fact-label">适合餐别</span>
                  <strong className="food-fact-value">
                    {props.food.suitable_meal_types.map((meal) => MEAL_TYPE_LABELS[meal]).join('、') || '未设置'}
                  </strong>
                </div>
              </div>
            )}
            <div className="food-fact-item">
              <div className={`food-fact-icon-wrapper tone-${getFactTone('适合场景', props.getSceneTags(props.food).join('、') || props.food.scene || props.food.category || '未设置')}`}>
                <FoodUiIcon name="tag" className="food-fact-icon" />
              </div>
              <div className="food-fact-info">
                <span className="food-fact-label">适合场景</span>
                <strong className="food-fact-value">
                  {props.getSceneTags(props.food).join('、') || props.food.scene || props.food.category || '未设置'}
                </strong>
              </div>
            </div>
          </div>
        </section>

        {showRelationPanel && (
          <section className="food-detail-section">
            <div className="food-detail-section-head">
              <h4>相关信息</h4>
              <span>{props.relation.summary}</span>
            </div>
            <div className="food-fact-grid">
              {props.relation.relationFacts.map((row) => (
                <div key={row.label} className="food-fact-item">
                  <div className={`food-fact-icon-wrapper tone-${getFactTone(row.label, row.value)}`}>
                    <FoodUiIcon name={getFactIcon(row.label)} className="food-fact-icon" />
                  </div>
                  <div className="food-fact-info">
                    <span className="food-fact-label">{row.label}</span>
                    <strong className="food-fact-value">{row.value}</strong>
                  </div>
                </div>
              ))}
            </div>
            <p className={`food-detail-empty ${props.relation.shortagePreview.length > 0 ? 'has-shortage' : ''}`}>
              {props.relation.shortagePreview.length > 0 && <span className="shortage-warning-icon">⚠</span>}
              {props.relation.detail}
            </p>
          </section>
        )}

        {props.recipe && (
          <section className="food-detail-section food-detail-recipe-card">
            <div className="food-detail-recipe-header">
              <span className="food-detail-recipe-badge">
                <FoodUiIcon name="bowl" className="food-detail-recipe-badge-icon" /> 家常菜谱
              </span>
              <h4 className="food-detail-recipe-title">{props.recipe.title}</h4>
            </div>

            <div className="food-detail-recipe-metrics">
              <div className="food-detail-recipe-metric-card">
                <strong className="food-detail-recipe-metric-value">{props.usage.count > 0 ? `${props.usage.count} 次` : '还没有记录'}</strong>
                <span className="food-detail-recipe-metric-label">餐食记录</span>
              </div>
              <div className="food-detail-recipe-metric-divider" />
              <div className="food-detail-recipe-metric-card">
                <strong className="food-detail-recipe-metric-value">{props.relation.lastMealLog ? formatDate(props.relation.lastMealLog.date) : '还没有记录'}</strong>
                <span className="food-detail-recipe-metric-label">最近一次</span>
              </div>
              <div className="food-detail-recipe-metric-divider" />
              <div className="food-detail-recipe-metric-card">
                <strong className="food-detail-recipe-metric-value">{props.recipe.ingredient_items.length} 种</strong>
                <span className="food-detail-recipe-metric-label">所需食材</span>
              </div>
            </div>

            {props.relation.shortagePreview.length > 0 ? (
              <div className="food-detail-recipe-status-alert missing">
                <span className="food-detail-recipe-alert-badge">需要补齐</span>
                <p className="food-detail-recipe-alert-text">
                  缺少 <strong>{props.relation.shortagePreview.length}</strong> 种食材：{props.relation.shortagePreview.join('、')}
                </p>
              </div>
            ) : isLinkedRecipeReady ? (
              <div className="food-detail-recipe-status-alert ready">
                <span className="food-detail-recipe-alert-badge">食材齐全</span>
                <p className="food-detail-recipe-alert-text">
                  所有食材均有库存，可以直接开始做。
                </p>
              </div>
            ) : (
              <div className="food-detail-recipe-status-alert missing">
                <span className="food-detail-recipe-alert-badge">
                  {linkedRecipeCard?.availabilityLabel ?? '暂无法判断'}
                </span>
                <p className="food-detail-recipe-alert-text">
                  {linkedRecipeCard?.availabilityDetail ?? '库存状态待更新'}
                </p>
              </div>
            )}

            {linkedRecipeCard && (
              <div className="food-detail-recipe-ingredients-pills">
                {linkedRecipeCard.ingredientAvailability.map((item) => (
                  <div
                    key={item.item.id}
                    className={`food-detail-recipe-ingredient-pill${
                      !isLinkedAvailabilityKnown ? '' : item.ready ? ' ready' : ' missing'
                    }`}
                  >
                    <span className="food-detail-recipe-pill-dot" />
                    <span className="food-detail-recipe-pill-name">{item.item.ingredient_name}</span>
                    <span className="food-detail-recipe-pill-status">
                      {!isLinkedAvailabilityKnown
                        ? `${item.item.quantity} ${item.item.unit}`
                        : item.ready
                          ? '已备齐'
                          : item.shortageType === 'presence'
                            ? '需补充'
                            : `缺少 ${item.missingQuantity} ${item.unit}`}
                    </span>
                  </div>
                ))}
              </div>
            )}

            {props.recipe.steps.length > 0 && (
              <div className="food-detail-recipe-steps-timeline">
                {props.recipe.steps.map((step, index) => (
                  <div key={step.id || `${props.recipe?.id}-step-${index}`} className="food-detail-recipe-timeline-item">
                    <div className="food-detail-recipe-timeline-badge">{index + 1}</div>
                    <div className="food-detail-recipe-timeline-content">
                      <p className="food-detail-recipe-timeline-text">{step.summary || step.text}</p>
                    </div>
                  </div>
                ))}
              </div>
            )}

            {!isArchived ? (
              <div className="food-detail-recipe-actions">
                <ActionButton tone="secondary" size="compact" type="button" onClick={() => props.onEditRecipe(props.food)} disabled={isBusy}>
                  编辑菜谱
                </ActionButton>
                {revertibleCookLog ? (
                  <ActionButton
                    tone="secondary"
                    size="compact"
                    type="button"
                    disabled={isBusy}
                    onClick={() => void handleRevertCookLog(revertibleCookLog.id)}
                  >
                    {revertingCookLogId === revertibleCookLog.id ? '正在撤销…' : '撤销最近做菜'}
                  </ActionButton>
                ) : null}
              </div>
            ) : null}
            {revertNotice ? (
              <div className="ui-inline-banner ui-inline-banner-success" role="status" aria-live="polite">
                <span className="ui-inline-banner-body">{revertNotice}</span>
              </div>
            ) : null}
            {revertError ? (
              <div className="ui-inline-banner ui-inline-banner-danger" role="alert">
                <span className="ui-inline-banner-body">{revertError}</span>
              </div>
            ) : null}
          </section>
        )}

        {props.isOutsideFood && (
          <section className="food-detail-section">
            <div className="food-detail-section-head">
              <h4>下次选择参考</h4>
              <span>{props.getRepurchaseLabel(props.food)}</span>
            </div>
            <div className="food-fact-grid">
              {showDistinctOutsidePlatform ? (
                <div className="food-fact-item">
                  <div className="food-fact-icon-wrapper tone-neutral">
                    <FoodUiIcon name={getFactIcon('来源')} className="food-fact-icon" />
                  </div>
                  <div className="food-fact-info">
                    <span className="food-fact-label">平台 / 位置</span>
                    <strong className="food-fact-value">{outsidePlatform}</strong>
                  </div>
                </div>
              ) : null}
              <div className="food-fact-item">
                <div className={`food-fact-icon-wrapper tone-${getFactTone('评分', props.food.rating == null ? '未评分' : `${props.food.rating} 分`)}`}>
                  <FoodUiIcon name={getFactIcon('评分')} className="food-fact-icon" />
                </div>
                <div className="food-fact-info">
                  <span className="food-fact-label">评分</span>
                  <strong className="food-fact-value">{props.food.rating == null ? '未评分' : `${props.food.rating} 分`}</strong>
                </div>
              </div>
              <div className="food-fact-item">
                <div className={`food-fact-icon-wrapper tone-${getFactTone('历史记录', props.usage.count > 0 ? `${props.usage.count} 次` : '还没有记录')}`}>
                  <FoodUiIcon name={getFactIcon('历史记录')} className="food-fact-icon" />
                </div>
                <div className="food-fact-info">
                  <span className="food-fact-label">历史记录</span>
                  <strong className="food-fact-value">{props.usage.count > 0 ? `${props.usage.count} 次` : '还没有记录'}</strong>
                </div>
              </div>
              <div className="food-fact-item">
                <div className={`food-fact-icon-wrapper tone-${getFactTone('最近一次', props.relation.lastMealLog ? '正常' : '还没有记录')}`}>
                  <FoodUiIcon name={getFactIcon('最近一次')} className="food-fact-icon" />
                </div>
                <div className="food-fact-info">
                  <span className="food-fact-label">最近一次</span>
                  <strong className="food-fact-value">{props.relation.lastMealLog ? formatDate(props.relation.lastMealLog.date) : '还没有记录'}</strong>
                </div>
              </div>
            </div>
          </section>
        )}

        {props.isReadyLikeFood && (
          <section className="food-detail-section">
            <div className="food-detail-section-head">
              <h4>库存与到期</h4>
              <span>{props.expiry ?? '未填写到期日'}</span>
            </div>
            <div className="food-fact-grid">
              <div className="food-fact-item">
                <div className={`food-fact-icon-wrapper tone-${getFactTone('到期日', expiryToneValue)}`}>
                  <FoodUiIcon name={getFactIcon('到期日')} className="food-fact-icon" />
                </div>
                <div className="food-fact-info">
                  <span className="food-fact-label">到期日期</span>
                  <strong className="food-fact-value">{props.food.expiry_date ? formatDate(props.food.expiry_date) : '未填写到期日'}</strong>
                </div>
              </div>
              <div className="food-fact-item">
                <div className={`food-fact-icon-wrapper tone-${getFactTone('餐食记录', props.usage.count > 0 ? `${props.usage.count} 次` : '还没有记录')}`}>
                  <FoodUiIcon name={getFactIcon('餐食记录')} className="food-fact-icon" />
                </div>
                <div className="food-fact-info">
                  <span className="food-fact-label">餐食记录</span>
                  <strong className="food-fact-value">{props.usage.count > 0 ? `${props.usage.count} 次` : '还没有记录'}</strong>
                </div>
              </div>
              <div className="food-fact-item">
                <div className={`food-fact-icon-wrapper tone-${getFactTone('最近一次', props.relation.lastMealLog ? '正常' : '还没有记录')}`}>
                  <FoodUiIcon name={getFactIcon('最近一次')} className="food-fact-icon" />
                </div>
                <div className="food-fact-info">
                  <span className="food-fact-label">最近一次</span>
                  <strong className="food-fact-value">{props.relation.lastMealLog ? formatDate(props.relation.lastMealLog.date) : '还没有记录'}</strong>
                </div>
              </div>
            </div>
            {props.food.stock_quantity == null && <p className="food-detail-empty">还没有库存数量，补充后更方便安排备用餐。</p>}
          </section>
        )}

        {!isArchived ? (
          <section className="food-detail-section food-detail-quick-section">
            <div className="food-detail-section-head">
              <h4>快速记录</h4>
              <span>选择日期和餐次</span>
            </div>
            <div className="food-detail-meal-actions">
              {props.detailMealOptions.map((item) => (
                <button key={item.value} type="button" disabled={isBusy} onClick={() => props.onQuickAdd(props.food, item.value)}>
                  + {item.label}
                </button>
              ))}
            </div>
          </section>
        ) : null}

        <section className="food-detail-section">
          <div className="food-detail-section-head">
            <h4>最近吃过</h4>
            <span>{props.usage.count > 0 ? `共 ${props.usage.count} 次 · 最近 ${props.relation.lastMealLog ? formatDate(props.relation.lastMealLog.date) : '还没有记录'}` : '还没有记录'}</span>
          </div>
          {props.history.length > 0 ? (
            <div className="food-detail-history">
              {props.history.map(({ log, entry }) => (
                <article key={log.id}>
                  <div>
                    <strong>{formatDate(log.date)} · {MEAL_TYPE_LABELS[log.meal_type]}</strong>
                    <span>{entry?.servings ?? 1} 份{entry?.note ? ` · ${entry.note}` : ''}</span>
                  </div>
                  <small className={!(log.mood || log.notes) ? 'history-badge-recorded' : 'history-badge-review'}>
                    {log.mood || log.notes || '已记录'}
                  </small>
                </article>
              ))}
            </div>
          ) : (
            <p className="food-detail-empty">还没有用餐记录。记下一餐后，这里会显示最近的用餐情况。</p>
          )}
        </section>

      </WorkspaceDrawer>
    </WorkspaceOverlayFrame>
  );
}
