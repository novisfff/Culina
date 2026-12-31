import { useEffect, useId, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from 'react';
import type { Food, MealType, Recipe, MediaAsset } from '../../api/types/food';
import type { MealLog } from '../../api/types/meal';
import {
  extractCookApiErrorMessage,
  useCookLogRevertState,
} from '../recipes/useCookLogRevertState';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { FOOD_TYPE_LABELS, MEAL_TYPE_LABELS, formatDate } from '../../lib/ui';
import { normalizeMultilineText, parseStructuredNote } from '../../lib/noteText';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import type { RecipeCardViewModel, RecipeIngredientAvailability } from '../recipes/workspaceModel';
import {
  ActionButton,
  FormActions,
  OverlayCloseButton,
  WorkspaceDrawer,
  WorkspaceOverlayFrame,
} from '../ui-kit';
import type { FoodInventoryConfirmationView } from './FoodWorkspaceHelpers';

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

type FoodDetailTabKey = 'overview' | 'recipe' | 'records';
type RecipeIngredientFilterKey = 'all' | 'missing' | 'ready';

type FoodMatrixCell = {
  key: string;
  label: string;
  value: string;
  tone: 'danger' | 'warning' | 'good' | 'neutral';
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

function getFactTone(label: string, value: string): 'warning' | 'good' | 'danger' | 'neutral' {
  const trimmed = value.trim();
  if (!trimmed || /^(?:未|还没|待|需要完善|尚未)/.test(trimmed)) return 'warning';
  if (label.includes('到期')) {
    if (trimmed.includes('已过期') || trimmed === '今天到期') return 'danger';
    if (trimmed.includes('天后到期') || trimmed.includes('临期')) return 'warning';
    return 'good';
  }
  if (/^(?:已完善|库存充足|已有|正常|想再吃)$/.test(trimmed) || (label === '评分' && /\d/.test(trimmed))) {
    return 'good';
  }
  return 'neutral';
}

function getDomainLabel(url: string): string {
  try {
    const parsed = new URL(url);
    return parsed.hostname.replace(/^www\./, '');
  } catch {
    return url;
  }
}

function formatShortMonthDay(dateValue: string): string {
  const match = dateValue.match(/^\d{4}-(\d{2})-(\d{2})/);
  if (!match) return formatDate(dateValue);
  return `${Number(match[1])}/${Number(match[2])}`;
}

export function FoodDetailDrawer({
  food,
  audienceText,
  cover,
  coverAsset,
  detailMealOptions,
  expiry,
  factRows,
  history,
  inventoryConfirmation,
  isOutsideFood,
  isQuickAdding,
  isReadyLikeFood,
  normalizedType,
  recipe,
  relation,
  status,
  usage,
  getDefaultMealType,
  getPrimaryFoodActionLabel,
  getRepurchaseLabel,
  getSecondaryFoodActionLabel,
  getSceneTags,
  onClose,
  onOpenPlanDialog,
  onStartCook,
  onEditRecipe,
  onQuickAdd,
  onEdit,
  onRestore,
  onRevertCookLog,
  isArchiving,
  isRevertingCookLog,
  isRestoreLoading,
  restoreUnavailableMessage,
  resolveAssetUrl,
  overlayRootClassName,
}: Props) {
  const titleId = useId();
  const tabsBaseId = useId();
  const [activeTab, setActiveTab] = useState<FoodDetailTabKey>('overview');
  const [ingredientFilter, setIngredientFilter] = useState<RecipeIngredientFilterKey>('all');
  const [readyIngredientsCollapsed, setReadyIngredientsCollapsed] = useState(false);
  const [photoPreviewOpen, setPhotoPreviewOpen] = useState(false);
  const [archiveError, setArchiveError] = useState<string | null>(null);
  const [isArchivePending, setIsArchivePending] = useState(false);
  const [notesExpanded, setNotesExpanded] = useState(false);

  const recipeCookLogs = recipe?.cook_logs ?? [];
  const {
    revertError,
    revertNotice,
    revertingCookLogId,
    isRevertBusy,
    isCookLogRevertible,
    handleRevertCookLog,
  } = useCookLogRevertState({
    resetKey: food.id,
    cookLogs: recipeCookLogs,
    onRevertCookLog,
    isExternalReverting: isRevertingCookLog,
    fallbackErrorMessage: '撤销做菜失败，请刷新后重试。',
  });

  useEffect(() => {
    setActiveTab('overview');
    setIngredientFilter('all');
    setReadyIngredientsCollapsed(false);
    setPhotoPreviewOpen(false);
    setArchiveError(null);
    setIsArchivePending(false);
    setNotesExpanded(false);
  }, [food.id]);

  useEffect(() => {
    if (!recipe && activeTab === 'recipe') {
      setActiveTab('overview');
    }
  }, [recipe, activeTab]);

  const revertibleCookLog = recipeCookLogs.find((log) => isCookLogRevertible(log)) ?? null;

  const linkedRecipeCard = relation.linkedRecipeCard;
  const isLinkedAvailabilityKnown = linkedRecipeCard ? (linkedRecipeCard.availabilityKnown ?? true) : false;
  const isLinkedRecipeReady = isLinkedAvailabilityKnown && linkedRecipeCard?.availability === 'ready';
  const coverUrl = resolveMediaUrl(coverAsset, 'large') ?? (cover ? resolveAssetUrl(cover) : undefined);
  const originalCoverUrl = resolveMediaUrl(coverAsset, 'original') ?? coverUrl;
  const isArchived = Boolean(food.archived_at);
  const canStartCook = !isArchived && normalizedType === 'selfMade' && Boolean(food.recipe_id);
  const isArchiveBusy = Boolean(isArchiving || isArchivePending);
  const isBusy = Boolean(isQuickAdding || isArchiveBusy || isRevertBusy);
  const canRestoreFood = Boolean(onRestore && isArchived);

  async function handleRestore() {
    if (!onRestore || isArchiveBusy) return;
    setArchiveError(null);
    setIsArchivePending(true);
    try {
      await onRestore(food);
    } catch (reason) {
      setArchiveError(extractCookApiErrorMessage(reason, '恢复食物失败，请刷新后重试。'));
    } finally {
      setIsArchivePending(false);
    }
  }

  function closeIfAllowed() {
    if (!isBusy) onClose();
  }

  const normalizedRoutineNote = normalizeMultilineText(food.routine_note);
  const normalizedNotes = normalizeMultilineText(food.notes);
  const isShortSingleLine = (text: string) => Boolean(text) && !text.includes('\n') && text.length <= 42 && !/https?:\/\//i.test(text);
  const hasShortRoutineNote = isShortSingleLine(normalizedRoutineNote);
  const hasShortNotesOnly = !normalizedRoutineNote && isShortSingleLine(normalizedNotes);

  const mealLabels = food.suitable_meal_types.map((meal) => MEAL_TYPE_LABELS[meal]);
  const mealSummary = mealLabels.length > 0 ? `适合${mealLabels.join('、')}` : '';
  const lastDateLabel = relation.lastMealLog ? formatDate(relation.lastMealLog.date) : null;
  const shortLastDateLabel = relation.lastMealLog ? formatShortMonthDay(relation.lastMealLog.date) : null;
  const usageSummary = usage.count > 0
    ? shortLastDateLabel
      ? `最近 ${shortLastDateLabel}`
      : `吃过 ${usage.count} 次`
    : '';

  const sceneTags = (() => {
    const tags = getSceneTags(food).map((tag) => tag.trim()).filter(Boolean);
    if (tags.length > 0) return tags;
    const fallback = (food.scene || food.category || '').trim();
    return fallback ? [fallback] : [];
  })();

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
  const headerSubtitle = hasShortRoutineNote
    ? normalizedRoutineNote
    : hasShortNotesOnly
      ? normalizedNotes
      : [mealSummary, usageSummary].filter(Boolean).join(' · ')
        || (parsedDetailNote.blocks.length > 0 ? '查看下方备注与说明' : '家庭食物档案');

  const noteSectionTitle = normalizedType === 'selfMade'
    ? '做法心得'
    : isOutsideFood
      ? '点单心得'
      : '食物备注';
  const noteMetaParts = [
    parsedDetailNote.numberedCount > 0 ? `${parsedDetailNote.numberedCount} 条要点` : '',
    parsedDetailNote.hasSourceLink ? '含来源' : '',
  ].filter(Boolean);
  const isNotesCollapsed = parsedDetailNote.isLong && !notesExpanded;

  const headerBadge = (() => {
    if (isArchived) {
      return { label: '已归档', className: 'food-detail-mini-badge tone-neutral' };
    }
    if (status.tone === 'danger' || status.tone === 'warning' || status.tone === 'attention') {
      return { label: status.label, className: `food-card-status tone-${status.tone}` };
    }
    if (food.favorite) {
      return { label: '已收藏', className: 'food-detail-mini-badge tone-good' };
    }
    if (status.tone === 'good') {
      return { label: status.label, className: 'food-card-status tone-good' };
    }
    if (food.repurchase === true) {
      return { label: '想再吃', className: 'food-detail-mini-badge tone-good' };
    }
    if (food.repurchase === false) {
      return { label: '近期不想再吃', className: 'food-detail-mini-badge tone-neutral' };
    }
    return null;
  })();

  const linkedIngredients = linkedRecipeCard?.ingredientAvailability ?? [];
  const missingIngredients = isLinkedAvailabilityKnown
    ? linkedIngredients.filter((item) => !item.ready)
    : [];
  const readyIngredients = isLinkedAvailabilityKnown
    ? linkedIngredients.filter((item) => item.ready)
    : [];
  const hasIngredientSplit = isLinkedAvailabilityKnown && missingIngredients.length > 0 && readyIngredients.length > 0;
  const activeIngredientFilter: RecipeIngredientFilterKey = hasIngredientSplit ? ingredientFilter : 'all';
  const showMissingGroup = activeIngredientFilter === 'all' || activeIngredientFilter === 'missing';
  const showReadyGroup = activeIngredientFilter === 'all' || activeIngredientFilter === 'ready';
  const readyProgressPercent = linkedIngredients.length > 0
    ? Math.round((readyIngredients.length / linkedIngredients.length) * 100)
    : 100;
  const totalMissingCount = missingIngredients.length > 0
    ? missingIngredients.length
    : relation.shortagePreview.length;
  const shortageNamesPreview = missingIngredients.length > 0
    ? missingIngredients.slice(0, 5).map((item) => item.item.ingredient_name).join('、')
      + (missingIngredients.length > 5 ? ' 等' : '')
    : relation.shortagePreview.join('、');

  const recipeMetaParts = recipe
    ? [
        `${recipe.ingredient_items.length} 种食材`,
        recipe.steps.length > 0 ? `${recipe.steps.length} 步` : '',
        recipe.prep_minutes ? `${recipe.prep_minutes} 分钟` : '',
        recipe.servings ? `${recipe.servings} 人份` : '',
      ].filter(Boolean)
    : [];

  const outsidePlatform = food.purchase_source?.trim() || '';
  const outsideSourceName = food.source_name?.trim() || '';
  const showDistinctOutsidePlatform = Boolean(outsidePlatform && outsidePlatform !== outsideSourceName);

  function buildFactMatrix(
    transform: (label: string, value: string) => FoodMatrixCell,
    fallbackCell?: (seen: Set<string>) => FoodMatrixCell | null,
  ): FoodMatrixCell[] {
    const seen = new Set<string>();
    const cells: FoodMatrixCell[] = [];
    for (const row of factRows) {
      const label = row.label.trim();
      if (seen.has(label)) continue;
      seen.add(label);
      cells.push(transform(label, row.value));
    }
    const extra = fallbackCell?.(seen);
    if (extra) cells.push(extra);
    return cells;
  }

  const readyMadeMatrix = isReadyLikeFood
    ? (() => {
        const expiryDisplay = food.expiry_date
          ? expiry && expiry !== `${formatDate(food.expiry_date)} 到期`
            ? `${formatDate(food.expiry_date)} · ${expiry}`
            : formatDate(food.expiry_date)
          : (expiry ?? '未填写到期日');
        const expiryCell: FoodMatrixCell = {
          key: 'expiry',
          label: '到期日期',
          value: expiryDisplay,
          tone: getFactTone('到期日期', expiry ?? expiryDisplay),
        };
        return buildFactMatrix(
          (label, value) =>
            label === '到期日' || label === '到期日期'
              ? expiryCell
              : { key: `fact-${label}`, label, value: value.trim() || '未填写', tone: getFactTone(label, value) },
          (seen) => (!seen.has('到期日') && !seen.has('到期日期') ? expiryCell : null),
        );
      })()
    : [];

  const outsideMatrix = isOutsideFood
    ? buildFactMatrix(
        (label, value) => {
          const isSourceCell = label === '店铺' || label === '餐厅';
          return {
            key: `fact-${label}`,
            label: isSourceCell && showDistinctOutsidePlatform ? `${label} / 平台` : label,
            value: isSourceCell && showDistinctOutsidePlatform ? `${value} · ${outsidePlatform}` : (value.trim() || '未填写'),
            tone: getFactTone(label, value),
          };
        },
        (seen) => {
          if (seen.has('评分')) return null;
          const ratingText = food.rating == null ? '未评分' : `${food.rating} 分`;
          return { key: 'rating', label: '评分', value: ratingText, tone: getFactTone('评分', ratingText) };
        },
      )
    : [];

  const decisionStrip = (() => {
    if (recipe) {
      if (totalMissingCount > 0) {
        return {
          tone: 'warning' as const,
          title: `缺 ${totalMissingCount} 种食材`,
          detail: shortageNamesPreview || '查看菜谱清单确认缺少的食材',
          actionLabel: '看清单 ›',
          onAction: () => setActiveTab('recipe'),
        };
      }
      if (isLinkedRecipeReady) {
        return {
          tone: 'good' as const,
          title: '食材齐全',
          detail: recipe.ingredient_items.length > 0
            ? `${recipe.ingredient_items.length} 种食材均有库存，可直接开始做`
            : '所有食材均有库存，可以直接开始做',
          actionLabel: '看步骤 ›',
          onAction: () => setActiveTab('recipe'),
        };
      }
      return {
        tone: 'neutral' as const,
        title: linkedRecipeCard?.availabilityLabel ?? '暂无法判断',
        detail: linkedRecipeCard?.availabilityDetail ?? '库存状态待更新',
        actionLabel: '看菜谱 ›',
        onAction: () => setActiveTab('recipe'),
      };
    }

    if (normalizedType === 'selfMade') {
      return {
        tone: 'warning' as const,
        title: '还没有关联菜谱',
        detail: relation.detail || '补充菜谱与用料后可以判断缺哪些食材。',
        actionLabel: !isArchived ? '去补充 ›' : null,
        onAction: !isArchived ? () => onEditRecipe(food) : undefined,
      };
    }

    if (isReadyLikeFood) {
      const expiryTone = getFactTone('到期日期', expiry ?? '');
      const stripTone: 'danger' | 'warning' | 'good' | 'neutral' =
        status.tone === 'danger' || expiryTone === 'danger'
          ? 'danger'
          : status.tone === 'warning' || expiryTone === 'warning'
            ? 'warning'
            : food.stock_quantity != null && food.stock_quantity > 0
              ? 'good'
              : 'neutral';
      const stockFact = factRows.find((r) => r.label === '库存')?.value;
      const locFact = factRows.find((r) => r.label === '存放位置')?.value;
      const detailParts = [stockFact ? `库存 ${stockFact}` : '', locFact || '', expiry || ''].filter(Boolean);
      return {
        tone: stripTone,
        title: status.tone === 'danger' || status.tone === 'warning'
          ? `${status.label} · ${status.detail}`
          : stockFact
            ? `当前库存 ${stockFact}`
            : '待补充库存数量',
        detail: detailParts.join(' · ') || '补充库存和到期日后更方便安排备用餐',
        actionLabel: null,
        onAction: undefined,
      };
    }

    const repurchaseLabel = getRepurchaseLabel(food);
    const titleParts = [
      food.rating != null ? `评分 ${food.rating} 分` : '',
      food.repurchase != null ? repurchaseLabel : '',
    ].filter(Boolean);
    const sourceDetail = [
      outsideSourceName || outsidePlatform || '',
      showDistinctOutsidePlatform ? outsidePlatform : '',
      food.price != null ? `参考 ¥${food.price}` : '',
    ].filter(Boolean).join(' · ');
    return {
      tone: food.repurchase === true ? ('good' as const) : ('neutral' as const),
      title: titleParts.join(' · ') || '下次选择参考',
      detail: sourceDetail || '补充店铺、价格和评分后，下次更容易做决定',
      actionLabel: null,
      onAction: undefined,
    };
  })();

  const tabs: Array<{
    key: FoodDetailTabKey;
    label: string;
    pill?: string;
    pillTone?: 'warning' | 'good';
    count?: number;
  }> = [
    { key: 'overview', label: '概览' },
    ...(recipe
      ? [{
          key: 'recipe' as const,
          label: '菜谱',
          ...(totalMissingCount > 0
            ? { pill: `缺 ${totalMissingCount}`, pillTone: 'warning' as const }
            : isLinkedRecipeReady
              ? { pill: '齐全', pillTone: 'good' as const }
              : recipe.ingredient_items.length > 0
                ? { count: recipe.ingredient_items.length }
                : {}),
        }]
      : []),
    {
      key: 'records',
      label: '记录',
      ...(usage.count > 0 ? { count: usage.count } : {}),
    },
  ];

  function handleTabKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    const keys = tabs.map((tab) => tab.key);
    const currentIndex = keys.indexOf(activeTab);
    if (currentIndex === -1) return;
    let nextIndex = -1;
    if (event.key === 'ArrowRight') nextIndex = (currentIndex + 1) % keys.length;
    else if (event.key === 'ArrowLeft') nextIndex = (currentIndex - 1 + keys.length) % keys.length;
    else if (event.key === 'Home') nextIndex = 0;
    else if (event.key === 'End') nextIndex = keys.length - 1;
    if (nextIndex !== -1) {
      event.preventDefault();
      const nextKey = keys[nextIndex];
      setActiveTab(nextKey);
      document.getElementById(`${tabsBaseId}-tab-${nextKey}`)?.focus();
    }
  }

  const footerActions = isArchived ? (
    <FormActions
      className="food-detail-actions food-detail-actions-footer"
      primaryPlacement="before-extra"
      primaryLabel={
        isRestoreLoading
          ? '加载关联做法中…'
          : canRestoreFood
            ? '恢复食物'
            : '关闭'
      }
      primaryDisabled={isBusy || Boolean(isRestoreLoading)}
      isSubmitting={isArchiveBusy}
      onPrimary={() => {
        if (isRestoreLoading) return;
        if (canRestoreFood) {
          void handleRestore();
          return;
        }
        onClose();
      }}
    />
  ) : (
    <FormActions
      className="food-detail-actions food-detail-actions-footer"
      primaryPlacement="before-extra"
      primaryLabel={canStartCook ? '开始做' : getPrimaryFoodActionLabel(food)}
      primaryDisabled={isBusy}
      isSubmitting={isBusy}
      onPrimary={() => {
        if (canStartCook && food.recipe_id) {
          onStartCook(food.recipe_id);
          return;
        }
        onQuickAdd(food, getDefaultMealType(food));
      }}
    >
      <ActionButton tone="secondary" type="button" onClick={() => onEdit(food)} disabled={isBusy}>
        {getSecondaryFoodActionLabel(food)}
      </ActionButton>
      <ActionButton tone="secondary" type="button" onClick={() => onOpenPlanDialog(food)} disabled={isBusy}>
        加入餐食计划
      </ActionButton>
    </FormActions>
  );

  const headerContent = (
    <div className="food-detail-identity-head">
      {coverUrl ? (
        <button
          type="button"
          className="food-detail-thumb-btn"
          aria-label={`查看 ${food.name} 大图`}
          onClick={() => setPhotoPreviewOpen(true)}
        >
          <MediaWithPlaceholder
            src={coverUrl}
            srcSet={buildMediaSrcSet(coverAsset)}
            sizes={buildMediaSizes('card')}
            fallbackSrc={originalCoverUrl}
            loading="eager"
            alt={food.name}
          />
          <span className="food-detail-thumb-zoom" aria-hidden="true">
            <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
              <circle cx="7" cy="7" r="4.5" />
              <path d="M10.5 10.5L14 14" />
            </svg>
          </span>
        </button>
      ) : (
        <div className="food-detail-thumb" aria-hidden="true">
          <MediaWithPlaceholder src={undefined} alt={food.name} />
        </div>
      )}
      <div className="food-detail-identity">
        <div className="food-detail-eyebrow-row">
          <span className="food-detail-type-label">{FOOD_TYPE_LABELS[normalizedType]}</span>
          {headerBadge ? (
            <span className={headerBadge.className}>
              <strong>{headerBadge.label}</strong>
            </span>
          ) : null}
        </div>
        <h3 id={titleId} className="food-detail-title">{food.name}</h3>
        <p className="food-detail-subtitle">{headerSubtitle}</p>
      </div>
    </div>
  );

  const revertBannerNode = revertibleCookLog && !isArchived ? (
    <div className="food-detail-revert-banner">
      <div className="food-detail-revert-copy">
        <strong>刚刚完成一次做菜</strong>
        <span>24 小时内可一键撤销并还原库存扣减</span>
      </div>
      <button
        type="button"
        className="food-detail-revert-btn"
        disabled={isBusy}
        onClick={() => void handleRevertCookLog(revertibleCookLog.id)}
      >
        {revertingCookLogId === revertibleCookLog.id ? '正在撤销…' : '撤销最近做菜'}
      </button>
    </div>
  ) : null;

  function renderNoteLink(url: string, label: string) {
    return (
      <a className="food-detail-note-link" href={url} target="_blank" rel="noopener noreferrer">
        {label} ↗
      </a>
    );
  }

  function renderMetricMatrixSection(
    title: string,
    meta: string,
    cells: FoodMatrixCell[],
    emptyHint?: string,
  ) {
    return (
      <section className="food-detail-section">
        <div className="food-detail-section-head">
          <h4>{title}</h4>
          <span>{meta}</span>
        </div>
        <div className="food-detail-metric-matrix">
          {cells.map((cell) => (
            <div key={cell.key} className={`food-detail-matrix-cell tone-${cell.tone}`}>
              <span className="food-detail-matrix-label">{cell.label}</span>
              <strong className="food-detail-matrix-value">{cell.value}</strong>
            </div>
          ))}
        </div>
        {emptyHint ? <p className="food-detail-empty">{emptyHint}</p> : null}
      </section>
    );
  }

  function renderTabPanel(key: FoodDetailTabKey, children: ReactNode) {
    return (
      <div
        id={`${tabsBaseId}-panel-${key}`}
        role="tabpanel"
        aria-labelledby={`${tabsBaseId}-tab-${key}`}
        className="food-detail-tabpanel"
        hidden={activeTab !== key}
      >
        {children}
      </div>
    );
  }

  function renderKvRow(label: string, children: ReactNode) {
    return (
      <div className="food-detail-kv-row">
        <span className="food-detail-kv-label">{label}</span>
        <div className="food-detail-kv-val">{children}</div>
      </div>
    );
  }

  function renderIngredientTile(
    key: string,
    name: string,
    quantity: number | string,
    unit: string,
    note: string | null | undefined,
    state: 'missing' | 'ready' | 'neutral',
    imageAsset?: MediaAsset | null,
    category?: string | null,
    shortageText?: string,
  ) {
    const asset = imageAsset ?? null;
    const thumbSrc = resolveMediaUrl(asset, 'thumb')
      ?? (asset?.url ? resolveAssetUrl(asset.url) : undefined);
    const fallbackSrc = resolveMediaUrl(asset, 'original') ?? thumbSrc;
    const reqQty = `${quantity} ${unit}`.trim();
    const reqWithNote = [reqQty, note?.trim() || ''].filter(Boolean).join(' · ');
    const stateClass = state === 'neutral' ? '' : ` is-${state}`;
    const desktopBadge = state === 'missing'
      ? shortageText
      : state === 'ready'
        ? '已备齐'
        : reqQty;
    return (
      <article
        key={key}
        className={`food-detail-ing-row${stateClass}`}
        title={
          state !== 'neutral'
            ? (reqWithNote ? `${name}（${reqWithNote}）` : name)
            : undefined
        }
      >
        <div className="food-detail-ing-media-wrap">
          <div className="food-detail-ing-media">
            <MediaWithPlaceholder
              src={thumbSrc}
              srcSet={asset ? buildMediaSrcSet(asset) : undefined}
              sizes={asset ? '44px' : undefined}
              fallbackSrc={fallbackSrc}
              category={category ?? undefined}
              showLabel={false}
              alt={name}
            />
          </div>
          {state !== 'neutral' ? (
            <span className="food-detail-ing-status-dot" aria-hidden="true" />
          ) : null}
        </div>
        <div className="food-detail-ing-info">
          <span className="food-detail-ing-name">{name}</span>
          <div className="food-detail-ing-sub food-detail-ing-mobile-status">
            {state === 'missing' ? (
              <span className="food-detail-ing-shortage">{shortageText}</span>
            ) : state === 'ready' ? (
              <>
                <span className="food-detail-ing-ready-label">已备齐</span>
                {reqQty ? <span className="food-detail-ing-qty-muted">· {reqQty}</span> : null}
              </>
            ) : (
              <span className="food-detail-ing-qty-muted">{reqQty}</span>
            )}
          </div>
          <div className="food-detail-ing-sub food-detail-ing-desktop-req">
            <span className="food-detail-ing-qty-muted">{reqWithNote}</span>
          </div>
        </div>
        <span className={`food-detail-ing-badge-desktop${stateClass}`}>{desktopBadge}</span>
      </article>
    );
  }

  function renderLinkedIngredientTile(
    item: RecipeIngredientAvailability,
    state: 'missing' | 'ready' | 'neutral',
  ) {
    return renderIngredientTile(
      item.item.id,
      item.item.ingredient_name,
      item.item.quantity,
      item.item.unit,
      item.item.note,
      state,
      item.ingredient?.image,
      item.ingredient?.category,
      state === 'missing'
        ? (item.shortageType === 'presence' ? '需补充' : `缺 ${item.missingQuantity} ${item.unit}`)
        : undefined,
    );
  }

  return (
    <>
      <WorkspaceOverlayFrame
        rootClassName={overlayRootClassName}
        labelledBy={titleId}
        busy={isBusy}
        onClose={closeIfAllowed}
        closeOnBackdrop={!isBusy}
      >
        <WorkspaceDrawer
          title={food.name}
          titleId={titleId}
          headerContent={headerContent}
          className="food-detail-drawer"
          busy={isBusy}
          onClose={closeIfAllowed}
          footerActions={footerActions}
        >
          <div className="food-detail-tabs-wrap">
            <div
              className="food-detail-tabs"
              role="tablist"
              aria-label="食物信息分类"
              onKeyDown={handleTabKeyDown}
            >
              {tabs.map((tab) => {
                const isSelected = activeTab === tab.key;
                return (
                  <button
                    key={tab.key}
                    id={`${tabsBaseId}-tab-${tab.key}`}
                    type="button"
                    role="tab"
                    className={`food-detail-tab${isSelected ? ' is-active' : ''}`}
                    aria-selected={isSelected}
                    aria-controls={`${tabsBaseId}-panel-${tab.key}`}
                    tabIndex={isSelected ? 0 : -1}
                    onClick={() => setActiveTab(tab.key)}
                  >
                    <span>{tab.label}</span>
                    {tab.pill ? (
                      <span className={`food-detail-tab-pill tone-${tab.pillTone}`}>{tab.pill}</span>
                    ) : tab.count != null ? (
                      <span className="food-detail-tab-count">{tab.count}</span>
                    ) : null}
                  </button>
                );
              })}
            </div>
          </div>

          {archiveError || (isArchived && restoreUnavailableMessage) ? (
            <div className="food-detail-archive-error" role="alert">
              <span>{archiveError ?? restoreUnavailableMessage}</span>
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

          {renderTabPanel(
            'overview',
            <>
              <div className={`food-detail-decision-strip tone-${decisionStrip.tone}`}>
                <div className="food-detail-decision-left">
                  <span className="food-detail-decision-dot" aria-hidden="true" />
                  <div className="food-detail-decision-copy">
                    <strong>{decisionStrip.title}</strong>
                    <span>{decisionStrip.detail}</span>
                  </div>
                </div>
                {decisionStrip.actionLabel && decisionStrip.onAction ? (
                  <button
                    type="button"
                    className="food-detail-decision-link"
                    disabled={isBusy}
                    onClick={decisionStrip.onAction}
                  >
                    {decisionStrip.actionLabel}
                  </button>
                ) : inventoryConfirmation ? (
                  <span
                    className={`food-detail-inventory-confirmation is-${inventoryConfirmation.confirmationTone}`}
                    title={
                      inventoryConfirmation.lastConfirmedAt
                        ? `上次确认 ${inventoryConfirmation.lastConfirmedAt.slice(0, 10)}`
                        : '还没有确认成品库存情况'
                    }
                  >
                    {inventoryConfirmation.confirmationLabel}
                  </span>
                ) : null}
              </div>

              {revertBannerNode}

              {isReadyLikeFood && readyMadeMatrix.length > 0
                ? renderMetricMatrixSection(
                    '库存与来源',
                    expiry ?? '未填写到期日',
                    readyMadeMatrix,
                    food.stock_quantity == null ? '还没有库存数量，补充后更方便安排备用餐。' : undefined,
                  )
                : null}

              {isOutsideFood && outsideMatrix.length > 0
                ? renderMetricMatrixSection('下次选择参考', getRepurchaseLabel(food), outsideMatrix)
                : null}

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
                                {block.url ? <> {renderNoteLink(block.url, getDomainLabel(block.url))}</> : null}
                              </span>
                            </p>
                          );
                        }
                        if (block.kind === 'source') {
                          return (
                            <div key={`note-${index}`} className="food-detail-note-source">
                              {block.text ? <span>{block.text}</span> : null}
                              {block.url ? renderNoteLink(block.url, block.url) : null}
                            </div>
                          );
                        }
                        return (
                          <p key={`note-${index}`} className="food-detail-note-paragraph">
                            {block.text}
                            {block.url ? <> {renderNoteLink(block.url, block.url)}</> : null}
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

              <section className="food-detail-section food-detail-attrs-card">
                <div className="food-detail-section-head">
                  <h4>基础属性</h4>
                </div>
                <div className="food-detail-kv-list">
                  {renderKvRow(
                    '适合餐别',
                    mealLabels.length > 0 ? (
                      mealLabels.map((label) => (
                        <span key={label} className="food-detail-tag-chip is-meal">{label}</span>
                      ))
                    ) : (
                      <span className="food-detail-kv-muted">未设置</span>
                    ),
                  )}
                  {renderKvRow(
                    '场景标签',
                    sceneTags.length > 0 ? (
                      sceneTags.map((tag) => (
                        <span key={tag} className="food-detail-tag-chip">{tag}</span>
                      ))
                    ) : (
                      <span className="food-detail-kv-muted">未设置</span>
                    ),
                  )}
                  {renderKvRow('家庭适应', <span className="food-detail-kv-text">{audienceText}</span>)}
                  {normalizedType === 'selfMade' && food.repurchase != null
                    ? renderKvRow(
                        '再吃意愿',
                        <span className={`food-detail-tag-chip${food.repurchase ? ' is-good' : ''}`}>
                          {getRepurchaseLabel(food)}
                        </span>,
                      )
                    : null}
                </div>
              </section>
            </>,
          )}

          {recipe
            ? renderTabPanel(
                'recipe',
                <>
                  <section className="food-detail-recipe-summary">
                    <div className="food-detail-recipe-bar">
                      <div className="food-detail-recipe-bar-copy">
                        {recipe.title.trim() && recipe.title.trim() !== food.name.trim() ? (
                          <strong>{recipe.title}</strong>
                        ) : null}
                        <div className="food-detail-recipe-meta-list">
                          {recipeMetaParts.map((part) => (
                            <span key={part} className="food-detail-recipe-meta-part">
                              {part}
                            </span>
                          ))}
                        </div>
                      </div>
                      {!isArchived ? (
                        <ActionButton
                          tone="secondary"
                          size="compact"
                          type="button"
                          onClick={() => onEditRecipe(food)}
                          disabled={isBusy}
                        >
                          编辑菜谱
                        </ActionButton>
                      ) : null}
                    </div>

                    {linkedIngredients.length > 0 && isLinkedAvailabilityKnown ? (
                      <div className="food-detail-recipe-progress">
                        <div className="food-detail-recipe-progress-head">
                          <strong className={missingIngredients.length > 0 ? 'is-missing' : 'is-ready'}>
                            {missingIngredients.length > 0
                              ? `还缺 ${missingIngredients.length} 种食材需补齐`
                              : '所有食材均已备齐，可直接开始做'}
                          </strong>
                          <span>
                            已备齐 {readyIngredients.length} / {linkedIngredients.length}
                          </span>
                        </div>
                        <div className="food-detail-recipe-progress-track" aria-hidden="true">
                          <div
                            className={`food-detail-recipe-progress-fill${missingIngredients.length > 0 ? ' is-partial' : ''}`}
                            style={{ width: `${readyProgressPercent}%` }}
                          />
                        </div>
                      </div>
                    ) : null}
                  </section>

                  <section className="food-detail-section">
                    <div className="food-detail-section-head">
                      <h4>所需食材</h4>
                      {hasIngredientSplit ? (
                        <div className="food-detail-ing-filter-strip" role="group" aria-label="按库存筛选食材">
                          {([
                            ['all', `全部 ${linkedIngredients.length}`, ''],
                            ['missing', `缺料 ${missingIngredients.length}`, ' is-missing'],
                            ['ready', `已备齐 ${readyIngredients.length}`, ' is-ready'],
                          ] as const).map(([filterKey, label, toneClass]) => (
                            <button
                              key={filterKey}
                              type="button"
                              className={`food-detail-ing-filter-pill${toneClass}${activeIngredientFilter === filterKey ? ' is-active' : ''}`}
                              aria-pressed={activeIngredientFilter === filterKey}
                              onClick={() => setIngredientFilter(filterKey)}
                            >
                              {label}
                            </button>
                          ))}
                        </div>
                      ) : (
                        <span>
                          {linkedIngredients.length > 0 && isLinkedAvailabilityKnown
                            ? missingIngredients.length > 0
                              ? `需补齐 · 共 ${linkedIngredients.length} 项`
                              : `全部已备齐 · 共 ${linkedIngredients.length} 项`
                            : `共 ${recipe.ingredient_items.length} 项`}
                        </span>
                      )}
                    </div>

                    {linkedIngredients.length > 0 && isLinkedAvailabilityKnown ? (
                      <div className="food-detail-ing-groups">
                        {showMissingGroup && missingIngredients.length > 0 ? (
                          <div className="food-detail-ing-group">
                            <div className="food-detail-ing-group-label is-missing">
                              <span>需补买（库存不足）</span>
                              <span>{missingIngredients.length} 项</span>
                            </div>
                            <div className="food-detail-ing-list">
                              {missingIngredients.map((item) => renderLinkedIngredientTile(item, 'missing'))}
                            </div>
                          </div>
                        ) : null}

                        {showReadyGroup && readyIngredients.length > 0 ? (
                          <div className="food-detail-ing-group">
                            <div className="food-detail-ing-group-label is-ready">
                              <span>家里已备齐</span>
                              {hasIngredientSplit && activeIngredientFilter === 'all' ? (
                                <button
                                  type="button"
                                  className="food-detail-ing-group-toggle"
                                  aria-expanded={!readyIngredientsCollapsed}
                                  onClick={() => setReadyIngredientsCollapsed((current) => !current)}
                                >
                                  {readyIngredients.length} 项 · {readyIngredientsCollapsed ? '展开 ▾' : '收起 ▴'}
                                </button>
                              ) : (
                                <span>{readyIngredients.length} 项</span>
                              )}
                            </div>
                            {!(hasIngredientSplit && activeIngredientFilter === 'all' && readyIngredientsCollapsed) ? (
                              <div className="food-detail-ing-list">
                                {readyIngredients.map((item) => renderLinkedIngredientTile(item, 'ready'))}
                              </div>
                            ) : null}
                          </div>
                        ) : null}
                      </div>
                    ) : linkedIngredients.length > 0 ? (
                      <div className="food-detail-ing-list">
                        {linkedIngredients.map((item) => renderLinkedIngredientTile(item, 'neutral'))}
                      </div>
                    ) : recipe.ingredient_items.length > 0 ? (
                      <div className="food-detail-ing-list">
                        {recipe.ingredient_items.map((item) =>
                          renderIngredientTile(item.id, item.ingredient_name, item.quantity, item.unit, item.note, 'neutral'),
                        )}
                      </div>
                    ) : (
                      <p className="food-detail-empty">这份菜谱还没有登记具体食材，点击上方「编辑菜谱」补充。</p>
                    )}
                  </section>

                  {recipe.steps.length > 0 ? (
                    <section className="food-detail-section">
                      <div className="food-detail-section-head">
                        <h4>做法步骤</h4>
                        <span>共 {recipe.steps.length} 步</span>
                      </div>
                      <div className="food-detail-recipe-steps-timeline">
                        {recipe.steps.map((step, index) => {
                          const rawTitle = step.title?.trim() || '';
                          const bodyText = (step.summary || step.text || '').trim();
                          const showStepTitle = Boolean(rawTitle && rawTitle !== bodyText);
                          const hasDuration = Boolean(step.estimated_minutes && step.estimated_minutes > 0);
                          const stepTip = step.tip?.trim() || '';
                          return (
                            <div key={step.id || `${recipe.id}-step-${index}`} className="food-detail-recipe-timeline-item">
                              <div className="food-detail-recipe-timeline-badge">{index + 1}</div>
                              <div className="food-detail-recipe-timeline-content">
                                {showStepTitle || hasDuration ? (
                                  <div className="food-detail-recipe-step-head">
                                    {showStepTitle ? <strong>{rawTitle}</strong> : <span />}
                                    {hasDuration ? (
                                      <span className="food-detail-recipe-step-time">{step.estimated_minutes} 分钟</span>
                                    ) : null}
                                  </div>
                                ) : null}
                                <p className="food-detail-recipe-timeline-text">{bodyText}</p>
                                {stepTip ? <p className="food-detail-recipe-step-tip">{stepTip}</p> : null}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </section>
                  ) : null}
                </>,
              )
            : null}

          {renderTabPanel(
            'records',
            <>
              {revertBannerNode}

              {!isArchived ? (
                <section className="food-detail-section food-detail-quick-section">
                  <div className="food-detail-section-head">
                    <h4>快速记录</h4>
                    <span>选择日期和餐次</span>
                  </div>
                  <div className="food-detail-meal-actions">
                    {detailMealOptions.map((item) => (
                      <button key={item.value} type="button" disabled={isBusy} onClick={() => onQuickAdd(food, item.value)}>
                        + {item.label}
                      </button>
                    ))}
                  </div>
                </section>
              ) : null}

              <section className="food-detail-section">
                <div className="food-detail-section-head">
                  <h4>最近吃过</h4>
                  <span>{usage.count > 0 ? `共 ${usage.count} 次 · 最近 ${lastDateLabel ?? '还没有记录'}` : '还没有记录'}</span>
                </div>
                {history.length > 0 ? (
                  <div className="food-detail-history">
                    {history.map(({ log, entry }) => (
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
            </>,
          )}
        </WorkspaceDrawer>
      </WorkspaceOverlayFrame>

      {photoPreviewOpen && coverUrl ? (
        <WorkspaceOverlayFrame
          portal
          labelledBy="food-detail-lightbox-title"
          rootClassName="food-detail-lightbox-root"
          onClose={() => setPhotoPreviewOpen(false)}
          closeOnBackdrop
        >
          <section
            className="food-detail-lightbox-panel workspace-overlay-panel"
            data-workspace-overlay-panel="true"
            role="dialog"
            aria-modal="true"
            aria-labelledby="food-detail-lightbox-title"
            onClick={(event) => event.stopPropagation()}
          >
            <header className="food-detail-lightbox-head">
              <h4 id="food-detail-lightbox-title">{food.name}</h4>
              <OverlayCloseButton
                surface="light"
                edgeAlign="header"
                aria-label="关闭大图预览"
                onClick={() => setPhotoPreviewOpen(false)}
              />
            </header>
            <div className="food-detail-lightbox-media">
              <MediaWithPlaceholder
                src={originalCoverUrl}
                srcSet={buildMediaSrcSet(coverAsset)}
                sizes={buildMediaSizes('hero')}
                fallbackSrc={coverUrl}
                loading="eager"
                alt={food.name}
              />
            </div>
          </section>
        </WorkspaceOverlayFrame>
      ) : null}
    </>
  );
}
