import { useEffect, useId, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import type { Food, MealType, Recipe, MediaAsset } from '../../api/types/food';
import type { MealLog } from '../../api/types/meal';
import { isApiError } from '../../api/request';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { FOOD_TYPE_LABELS, MEAL_TYPE_LABELS, formatDate } from '../../lib/ui';
import { normalizeMultilineText, parseStructuredNote } from '../../lib/noteText';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import type { RecipeCardViewModel } from '../recipes/workspaceModel';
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

function getFactTone(label: string, value: string): 'warning' | 'good' | 'danger' | 'neutral' {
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
    return 'good';
  }
  if (
    trimmed === '已完善'
    || trimmed === '库存充足'
    || trimmed === '已有'
    || trimmed === '正常'
    || trimmed === '想再吃'
  ) {
    return 'good';
  }
  if (label === '评分' && /\d/.test(trimmed)) {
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

export function FoodDetailDrawer(props: Props) {
  const titleId = useId();
  const tabsBaseId = useId();
  const [activeTab, setActiveTab] = useState<FoodDetailTabKey>('overview');
  const [ingredientFilter, setIngredientFilter] = useState<RecipeIngredientFilterKey>('all');
  const [readyIngredientsCollapsed, setReadyIngredientsCollapsed] = useState(false);
  const [photoPreviewOpen, setPhotoPreviewOpen] = useState(false);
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
    setActiveTab('overview');
    setIngredientFilter('all');
    setReadyIngredientsCollapsed(false);
    setPhotoPreviewOpen(false);
    setArchiveError(null);
    setIsArchivePending(false);
    setNotesExpanded(false);
    setRevertError(null);
    setRevertNotice(null);
    setRevertingCookLogId(null);
  }, [props.food.id]);

  useEffect(() => {
    if (!props.recipe && activeTab === 'recipe') {
      setActiveTab('overview');
    }
  }, [props.recipe, activeTab]);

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
  const originalCoverUrl = resolveMediaUrl(props.coverAsset, 'original') ?? coverUrl;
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

  const normalizedRoutineNote = normalizeMultilineText(props.food.routine_note);
  const normalizedNotes = normalizeMultilineText(props.food.notes);
  const isShortSingleLine = (text: string) => Boolean(text) && !text.includes('\n') && text.length <= 42 && !/https?:\/\//i.test(text);
  const hasShortRoutineNote = isShortSingleLine(normalizedRoutineNote);
  const hasShortNotesOnly = !normalizedRoutineNote && isShortSingleLine(normalizedNotes);

  const mealLabels = props.food.suitable_meal_types.map((meal) => MEAL_TYPE_LABELS[meal]);
  const mealSummary = mealLabels.length > 0 ? `适合${mealLabels.join('、')}` : '';
  const lastDateLabel = props.relation.lastMealLog ? formatDate(props.relation.lastMealLog.date) : null;
  const shortLastDateLabel = props.relation.lastMealLog ? formatShortMonthDay(props.relation.lastMealLog.date) : null;
  const usageSummary = props.usage.count > 0
    ? shortLastDateLabel
      ? `最近 ${shortLastDateLabel}`
      : `吃过 ${props.usage.count} 次`
    : '';

  const sceneTags = (() => {
    const tags = props.getSceneTags(props.food).map((tag) => tag.trim()).filter(Boolean);
    if (tags.length > 0) return tags;
    const fallback = (props.food.scene || props.food.category || '').trim();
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

  const noteSectionTitle = props.normalizedType === 'selfMade'
    ? '做法心得'
    : props.isOutsideFood
      ? '点单心得'
      : '食物备注';
  const noteMetaParts = [
    parsedDetailNote.numberedCount > 0 ? `${parsedDetailNote.numberedCount} 条要点` : '',
    parsedDetailNote.hasSourceLink ? '含来源' : '',
  ].filter(Boolean);
  const isNotesCollapsed = parsedDetailNote.isLong && !notesExpanded;

  // High-signal header status badge (never displays empty "还没有选择" noise)
  const headerBadge = (() => {
    if (isArchived) {
      return { label: '已归档', className: 'food-detail-mini-badge tone-neutral' };
    }
    if (props.status.tone === 'danger') {
      return { label: props.status.label, className: 'food-card-status tone-danger' };
    }
    if (props.status.tone === 'warning') {
      return { label: props.status.label, className: 'food-card-status tone-warning' };
    }
    if (props.status.tone === 'attention') {
      return { label: props.status.label, className: 'food-card-status tone-attention' };
    }
    if (props.food.favorite) {
      return { label: '已收藏', className: 'food-detail-mini-badge tone-good' };
    }
    if (props.status.tone === 'good') {
      return { label: props.status.label, className: 'food-card-status tone-good' };
    }
    if (props.food.repurchase === true) {
      return { label: '想再吃', className: 'food-detail-mini-badge tone-good' };
    }
    if (props.food.repurchase === false) {
      return { label: '近期不想再吃', className: 'food-detail-mini-badge tone-neutral' };
    }
    return null;
  })();

  // Recipe ingredient grouping (Missing first -> Ready second)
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
    : props.relation.shortagePreview.length;
  const shortageNamesPreview = missingIngredients.length > 0
    ? missingIngredients.slice(0, 5).map((item) => item.item.ingredient_name).join('、')
      + (missingIngredients.length > 5 ? ' 等' : '')
    : props.relation.shortagePreview.join('、');

  const recipeMetaParts = props.recipe
    ? [
        `${props.recipe.ingredient_items.length} 种食材`,
        props.recipe.steps.length > 0 ? `${props.recipe.steps.length} 步` : '',
        props.recipe.prep_minutes ? `${props.recipe.prep_minutes} 分钟` : '',
        props.recipe.servings ? `${props.recipe.servings} 人份` : '',
      ].filter(Boolean)
    : [];

  // Deduplicated 2x2 matrices for ReadyMade and Outside foods
  const outsidePlatform = props.food.purchase_source?.trim() || '';
  const outsideSourceName = props.food.source_name?.trim() || '';
  const showDistinctOutsidePlatform = Boolean(outsidePlatform && outsidePlatform !== outsideSourceName);

  const readyMadeMatrix: FoodMatrixCell[] = (() => {
    if (!props.isReadyLikeFood) return [];
    const cells: FoodMatrixCell[] = [];
    const seenLabels = new Set<string>();
    const expiryDisplay = props.food.expiry_date
      ? props.expiry && props.expiry !== `${formatDate(props.food.expiry_date)} 到期`
        ? `${formatDate(props.food.expiry_date)} · ${props.expiry}`
        : formatDate(props.food.expiry_date)
      : (props.expiry ?? '未填写到期日');
    const expiryTone = getFactTone('到期日期', props.expiry ?? expiryDisplay);

    for (const row of props.factRows) {
      const normalizedLabel = row.label.trim();
      if (seenLabels.has(normalizedLabel)) continue;
      seenLabels.add(normalizedLabel);
      if (normalizedLabel === '到期日' || normalizedLabel === '到期日期') {
        cells.push({
          key: 'expiry',
          label: '到期日期',
          value: expiryDisplay,
          tone: expiryTone,
        });
      } else {
        cells.push({
          key: `fact-${normalizedLabel}`,
          label: normalizedLabel,
          value: row.value.trim() || '未填写',
          tone: getFactTone(normalizedLabel, row.value),
        });
      }
    }
    if (!seenLabels.has('到期日') && !seenLabels.has('到期日期')) {
      cells.push({
        key: 'expiry',
        label: '到期日期',
        value: expiryDisplay,
        tone: expiryTone,
      });
    }
    return cells;
  })();

  const outsideMatrix: FoodMatrixCell[] = (() => {
    if (!props.isOutsideFood) return [];
    const cells: FoodMatrixCell[] = [];
    const seenLabels = new Set<string>();
    for (const row of props.factRows) {
      const normalizedLabel = row.label.trim();
      if (seenLabels.has(normalizedLabel)) continue;
      seenLabels.add(normalizedLabel);
      const isSourceCell = normalizedLabel === '店铺' || normalizedLabel === '餐厅';
      const displayValue = isSourceCell && showDistinctOutsidePlatform
        ? `${row.value} · ${outsidePlatform}`
        : (row.value.trim() || '未填写');
      cells.push({
        key: `fact-${normalizedLabel}`,
        label: isSourceCell && showDistinctOutsidePlatform ? `${normalizedLabel} / 平台` : normalizedLabel,
        value: displayValue,
        tone: getFactTone(normalizedLabel, row.value),
      });
    }
    if (!seenLabels.has('评分')) {
      const ratingText = props.food.rating == null ? '未评分' : `${props.food.rating} 分`;
      cells.push({
        key: 'rating',
        label: '评分',
        value: ratingText,
        tone: getFactTone('评分', ratingText),
      });
    }
    return cells;
  })();

  // Decision Strip at top of Overview
  const decisionStrip = (() => {
    if (props.recipe) {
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
          detail: props.recipe.ingredient_items.length > 0
            ? `${props.recipe.ingredient_items.length} 种食材均有库存，可直接开始做`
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

    if (props.normalizedType === 'selfMade') {
      return {
        tone: 'warning' as const,
        title: '还没有关联菜谱',
        detail: props.relation.detail || '补充菜谱与用料后可以判断缺哪些食材。',
        actionLabel: !isArchived ? '去补充 ›' : null,
        onAction: !isArchived ? () => props.onEditRecipe(props.food) : undefined,
      };
    }

    if (props.isReadyLikeFood) {
      const expiryTone = getFactTone('到期日期', props.expiry ?? '');
      const stripTone: 'danger' | 'warning' | 'good' | 'neutral' =
        props.status.tone === 'danger' || expiryTone === 'danger'
          ? 'danger'
          : props.status.tone === 'warning' || expiryTone === 'warning'
            ? 'warning'
            : props.food.stock_quantity != null && props.food.stock_quantity > 0
              ? 'good'
              : 'neutral';
      const stockFact = props.factRows.find((r) => r.label === '库存')?.value;
      const locFact = props.factRows.find((r) => r.label === '存放位置')?.value;
      const detailParts = [
        stockFact ? `库存 ${stockFact}` : '',
        locFact || '',
        props.expiry || '',
      ].filter(Boolean);
      return {
        tone: stripTone,
        title: props.status.tone === 'danger' || props.status.tone === 'warning'
          ? `${props.status.label} · ${props.status.detail}`
          : stockFact
            ? `当前库存 ${stockFact}`
            : '待补充库存数量',
        detail: detailParts.join(' · ') || '补充库存和到期日后更方便安排备用餐',
        actionLabel: null,
        onAction: undefined,
      };
    }

    // Outside food (takeout / diningOut)
    const repurchaseLabel = props.getRepurchaseLabel(props.food);
    const hasRepurchase = props.food.repurchase != null;
    const ratingStr = props.food.rating != null ? `评分 ${props.food.rating} 分` : '';
    const titleParts = [ratingStr, hasRepurchase ? repurchaseLabel : ''].filter(Boolean);
    const sourceDetail = [
      outsideSourceName || outsidePlatform || '',
      showDistinctOutsidePlatform ? outsidePlatform : '',
      props.food.price != null ? `参考 ¥${props.food.price}` : '',
    ].filter(Boolean).join(' · ');
    return {
      tone: props.food.repurchase === true ? ('good' as const) : ('neutral' as const),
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
    ...(props.recipe
      ? [{
          key: 'recipe' as const,
          label: '菜谱',
          ...(totalMissingCount > 0
            ? { pill: `缺 ${totalMissingCount}`, pillTone: 'warning' as const }
            : isLinkedRecipeReady
              ? { pill: '齐全', pillTone: 'good' as const }
              : props.recipe.ingredient_items.length > 0
                ? { count: props.recipe.ingredient_items.length }
                : {}),
        }]
      : []),
    {
      key: 'records',
      label: '记录',
      ...(props.usage.count > 0 ? { count: props.usage.count } : {}),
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

  const headerContent = (
    <div className="food-detail-identity-head">
      {coverUrl ? (
        <button
          type="button"
          className="food-detail-thumb-btn"
          aria-label={`查看 ${props.food.name} 大图`}
          onClick={() => setPhotoPreviewOpen(true)}
        >
          <MediaWithPlaceholder
            src={coverUrl}
            srcSet={buildMediaSrcSet(props.coverAsset)}
            sizes={buildMediaSizes('card')}
            fallbackSrc={originalCoverUrl}
            loading="eager"
            alt={props.food.name}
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
          <MediaWithPlaceholder
            src={undefined}
            alt={props.food.name}
          />
        </div>
      )}
      <div className="food-detail-identity">
        <div className="food-detail-eyebrow-row">
          <span className="food-detail-type-label">{FOOD_TYPE_LABELS[props.normalizedType]}</span>
          {headerBadge ? (
            <span className={headerBadge.className}>
              <strong>{headerBadge.label}</strong>
            </span>
          ) : null}
        </div>
        <h3 id={titleId} className="food-detail-title">{props.food.name}</h3>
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

  return (
    <>
      <WorkspaceOverlayFrame
        rootClassName={props.overlayRootClassName}
        labelledBy={titleId}
        busy={isBusy}
        onClose={closeIfAllowed}
        closeOnBackdrop={!isBusy}
      >
        <WorkspaceDrawer
          title={props.food.name}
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

          {archiveError || (isArchived && props.restoreUnavailableMessage) ? (
            <div className="food-detail-archive-error" role="alert">
              <span>{archiveError ?? props.restoreUnavailableMessage}</span>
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

          {/* TAB 1: OVERVIEW */}
          <div
            id={`${tabsBaseId}-panel-overview`}
            role="tabpanel"
            aria-labelledby={`${tabsBaseId}-tab-overview`}
            className="food-detail-tabpanel"
            hidden={activeTab !== 'overview'}
          >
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
              ) : props.inventoryConfirmation ? (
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

            {revertBannerNode}

            {props.isReadyLikeFood && readyMadeMatrix.length > 0 ? (
              <section className="food-detail-section">
                <div className="food-detail-section-head">
                  <h4>库存与来源</h4>
                  <span>{props.expiry ?? '未填写到期日'}</span>
                </div>
                <div className="food-detail-metric-matrix">
                  {readyMadeMatrix.map((cell) => (
                    <div key={cell.key} className={`food-detail-matrix-cell tone-${cell.tone}`}>
                      <span className="food-detail-matrix-label">{cell.label}</span>
                      <strong className="food-detail-matrix-value">{cell.value}</strong>
                    </div>
                  ))}
                </div>
                {props.food.stock_quantity == null ? (
                  <p className="food-detail-empty">还没有库存数量，补充后更方便安排备用餐。</p>
                ) : null}
              </section>
            ) : null}

            {props.isOutsideFood && outsideMatrix.length > 0 ? (
              <section className="food-detail-section">
                <div className="food-detail-section-head">
                  <h4>下次选择参考</h4>
                  <span>{props.getRepurchaseLabel(props.food)}</span>
                </div>
                <div className="food-detail-metric-matrix">
                  {outsideMatrix.map((cell) => (
                    <div key={cell.key} className={`food-detail-matrix-cell tone-${cell.tone}`}>
                      <span className="food-detail-matrix-label">{cell.label}</span>
                      <strong className="food-detail-matrix-value">{cell.value}</strong>
                    </div>
                  ))}
                </div>
              </section>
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
                                    {getDomainLabel(block.url)} ↗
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
                                {block.url} ↗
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

            <section className="food-detail-section food-detail-attrs-card">
              <div className="food-detail-section-head">
                <h4>基础属性</h4>
              </div>
              <div className="food-detail-kv-list">
                <div className="food-detail-kv-row">
                  <span className="food-detail-kv-label">适合餐别</span>
                  <div className="food-detail-kv-val">
                    {mealLabels.length > 0 ? (
                      mealLabels.map((label) => (
                        <span key={label} className="food-detail-tag-chip is-meal">{label}</span>
                      ))
                    ) : (
                      <span className="food-detail-kv-muted">未设置</span>
                    )}
                  </div>
                </div>
                <div className="food-detail-kv-row">
                  <span className="food-detail-kv-label">场景标签</span>
                  <div className="food-detail-kv-val">
                    {sceneTags.length > 0 ? (
                      sceneTags.map((tag) => (
                        <span key={tag} className="food-detail-tag-chip">{tag}</span>
                      ))
                    ) : (
                      <span className="food-detail-kv-muted">未设置</span>
                    )}
                  </div>
                </div>
                <div className="food-detail-kv-row">
                  <span className="food-detail-kv-label">家庭适应</span>
                  <div className="food-detail-kv-val">
                    <span className="food-detail-kv-text">{props.audienceText}</span>
                  </div>
                </div>
                {props.normalizedType === 'selfMade' && props.food.repurchase != null ? (
                  <div className="food-detail-kv-row">
                    <span className="food-detail-kv-label">再吃意愿</span>
                    <div className="food-detail-kv-val">
                      <span className={`food-detail-tag-chip${props.food.repurchase ? ' is-good' : ''}`}>
                        {props.getRepurchaseLabel(props.food)}
                      </span>
                    </div>
                  </div>
                ) : null}
              </div>
            </section>
          </div>

          {/* TAB 2: RECIPE */}
          {props.recipe ? (
            <div
              id={`${tabsBaseId}-panel-recipe`}
              role="tabpanel"
              aria-labelledby={`${tabsBaseId}-tab-recipe`}
              className="food-detail-tabpanel"
              hidden={activeTab !== 'recipe'}
            >
              <section className="food-detail-recipe-summary">
                <div className="food-detail-recipe-bar">
                  <div className="food-detail-recipe-bar-copy">
                    {props.recipe.title.trim() && props.recipe.title.trim() !== props.food.name.trim() ? (
                      <strong>{props.recipe.title}</strong>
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
                      onClick={() => props.onEditRecipe(props.food)}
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
                      <button
                        type="button"
                        className={`food-detail-ing-filter-pill${activeIngredientFilter === 'all' ? ' is-active' : ''}`}
                        aria-pressed={activeIngredientFilter === 'all'}
                        onClick={() => setIngredientFilter('all')}
                      >
                        全部 {linkedIngredients.length}
                      </button>
                      <button
                        type="button"
                        className={`food-detail-ing-filter-pill is-missing${activeIngredientFilter === 'missing' ? ' is-active' : ''}`}
                        aria-pressed={activeIngredientFilter === 'missing'}
                        onClick={() => setIngredientFilter('missing')}
                      >
                        缺料 {missingIngredients.length}
                      </button>
                      <button
                        type="button"
                        className={`food-detail-ing-filter-pill is-ready${activeIngredientFilter === 'ready' ? ' is-active' : ''}`}
                        aria-pressed={activeIngredientFilter === 'ready'}
                        onClick={() => setIngredientFilter('ready')}
                      >
                        已备齐 {readyIngredients.length}
                      </button>
                    </div>
                  ) : (
                    <span>
                      {linkedIngredients.length > 0 && isLinkedAvailabilityKnown
                        ? missingIngredients.length > 0
                          ? `需补齐 · 共 ${linkedIngredients.length} 项`
                          : `全部已备齐 · 共 ${linkedIngredients.length} 项`
                        : `共 ${props.recipe.ingredient_items.length} 项`}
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
                          {missingIngredients.map((item) => {
                            const imageAsset = item.ingredient?.image ?? null;
                            const thumbSrc = resolveMediaUrl(imageAsset, 'thumb')
                              ?? (imageAsset?.url ? props.resolveAssetUrl(imageAsset.url) : undefined);
                            const fallbackSrc = resolveMediaUrl(imageAsset, 'original') ?? thumbSrc;
                            const shortageText = item.shortageType === 'presence'
                              ? '需补充'
                              : `缺 ${item.missingQuantity} ${item.unit}`;
                            const reqQty = `${item.item.quantity} ${item.item.unit}`.trim();
                            const reqWithNote = [reqQty, item.item.note?.trim() || ''].filter(Boolean).join(' · ');
                            return (
                              <article
                                key={item.item.id}
                                className="food-detail-ing-row is-missing"
                                title={reqWithNote ? `${item.item.ingredient_name}（${reqWithNote}）` : item.item.ingredient_name}
                              >
                                <div className="food-detail-ing-media-wrap">
                                  <div className="food-detail-ing-media">
                                    <MediaWithPlaceholder
                                      src={thumbSrc}
                                      srcSet={buildMediaSrcSet(imageAsset)}
                                      sizes="44px"
                                      fallbackSrc={fallbackSrc}
                                      category={item.ingredient?.category}
                                      showLabel={false}
                                      alt={item.item.ingredient_name}
                                    />
                                  </div>
                                  <span className="food-detail-ing-status-dot" aria-hidden="true" />
                                </div>
                                <div className="food-detail-ing-info">
                                  <span className="food-detail-ing-name">{item.item.ingredient_name}</span>
                                  <div className="food-detail-ing-sub food-detail-ing-mobile-status">
                                    <span className="food-detail-ing-shortage">{shortageText}</span>
                                  </div>
                                  <div className="food-detail-ing-sub food-detail-ing-desktop-req">
                                    <span className="food-detail-ing-qty-muted">{reqWithNote}</span>
                                  </div>
                                </div>
                                <span className="food-detail-ing-badge-desktop is-missing">{shortageText}</span>
                              </article>
                            );
                          })}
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
                            {readyIngredients.map((item) => {
                              const imageAsset = item.ingredient?.image ?? null;
                              const thumbSrc = resolveMediaUrl(imageAsset, 'thumb')
                                ?? (imageAsset?.url ? props.resolveAssetUrl(imageAsset.url) : undefined);
                              const fallbackSrc = resolveMediaUrl(imageAsset, 'original') ?? thumbSrc;
                              const reqQty = `${item.item.quantity} ${item.item.unit}`.trim();
                              const reqWithNote = [reqQty, item.item.note?.trim() || ''].filter(Boolean).join(' · ');
                              return (
                                <article
                                  key={item.item.id}
                                  className="food-detail-ing-row is-ready"
                                  title={reqWithNote ? `${item.item.ingredient_name}（${reqWithNote}）` : item.item.ingredient_name}
                                >
                                  <div className="food-detail-ing-media-wrap">
                                    <div className="food-detail-ing-media">
                                      <MediaWithPlaceholder
                                        src={thumbSrc}
                                        srcSet={buildMediaSrcSet(imageAsset)}
                                        sizes="44px"
                                        fallbackSrc={fallbackSrc}
                                        category={item.ingredient?.category}
                                        showLabel={false}
                                        alt={item.item.ingredient_name}
                                      />
                                    </div>
                                    <span className="food-detail-ing-status-dot" aria-hidden="true" />
                                  </div>
                                  <div className="food-detail-ing-info">
                                    <span className="food-detail-ing-name">{item.item.ingredient_name}</span>
                                    <div className="food-detail-ing-sub food-detail-ing-mobile-status">
                                      <span className="food-detail-ing-ready-label">已备齐</span>
                                      {reqQty ? <span className="food-detail-ing-qty-muted">· {reqQty}</span> : null}
                                    </div>
                                    <div className="food-detail-ing-sub food-detail-ing-desktop-req">
                                      <span className="food-detail-ing-qty-muted">{reqWithNote}</span>
                                    </div>
                                  </div>
                                  <span className="food-detail-ing-badge-desktop is-ready">已备齐</span>
                                </article>
                              );
                            })}
                          </div>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                ) : linkedIngredients.length > 0 ? (
                  <div className="food-detail-ing-list">
                    {linkedIngredients.map((item) => {
                      const imageAsset = item.ingredient?.image ?? null;
                      const thumbSrc = resolveMediaUrl(imageAsset, 'thumb')
                        ?? (imageAsset?.url ? props.resolveAssetUrl(imageAsset.url) : undefined);
                      const fallbackSrc = resolveMediaUrl(imageAsset, 'original') ?? thumbSrc;
                      const reqQty = `${item.item.quantity} ${item.item.unit}`.trim();
                      const reqWithNote = [reqQty, item.item.note?.trim() || ''].filter(Boolean).join(' · ');
                      return (
                        <article key={item.item.id} className="food-detail-ing-row">
                          <div className="food-detail-ing-media-wrap">
                            <div className="food-detail-ing-media">
                              <MediaWithPlaceholder
                                src={thumbSrc}
                                srcSet={buildMediaSrcSet(imageAsset)}
                                sizes="44px"
                                fallbackSrc={fallbackSrc}
                                category={item.ingredient?.category}
                                showLabel={false}
                                alt={item.item.ingredient_name}
                              />
                            </div>
                          </div>
                          <div className="food-detail-ing-info">
                            <span className="food-detail-ing-name">{item.item.ingredient_name}</span>
                            <div className="food-detail-ing-sub food-detail-ing-mobile-status">
                              <span className="food-detail-ing-qty-muted">{reqQty}</span>
                            </div>
                            <div className="food-detail-ing-sub food-detail-ing-desktop-req">
                              <span className="food-detail-ing-qty-muted">{reqWithNote}</span>
                            </div>
                          </div>
                          <span className="food-detail-ing-badge-desktop">{reqQty}</span>
                        </article>
                      );
                    })}
                  </div>
                ) : props.recipe.ingredient_items.length > 0 ? (
                  <div className="food-detail-ing-list">
                    {props.recipe.ingredient_items.map((item) => {
                      const reqQty = `${item.quantity} ${item.unit}`.trim();
                      const reqWithNote = [reqQty, item.note?.trim() || ''].filter(Boolean).join(' · ');
                      return (
                        <article key={item.id} className="food-detail-ing-row">
                          <div className="food-detail-ing-media-wrap">
                            <div className="food-detail-ing-media">
                              <MediaWithPlaceholder
                                src={undefined}
                                showLabel={false}
                                alt={item.ingredient_name}
                              />
                            </div>
                          </div>
                          <div className="food-detail-ing-info">
                            <span className="food-detail-ing-name">{item.ingredient_name}</span>
                            <div className="food-detail-ing-sub food-detail-ing-mobile-status">
                              <span className="food-detail-ing-qty-muted">{reqQty}</span>
                            </div>
                            <div className="food-detail-ing-sub food-detail-ing-desktop-req">
                              <span className="food-detail-ing-qty-muted">{reqWithNote}</span>
                            </div>
                          </div>
                          <span className="food-detail-ing-badge-desktop">{reqQty}</span>
                        </article>
                      );
                    })}
                  </div>
                ) : (
                  <p className="food-detail-empty">这份菜谱还没有登记具体食材，点击上方「编辑菜谱」补充。</p>
                )}
              </section>

              {props.recipe.steps.length > 0 ? (
                <section className="food-detail-section">
                  <div className="food-detail-section-head">
                    <h4>做法步骤</h4>
                    <span>共 {props.recipe.steps.length} 步</span>
                  </div>
                  <div className="food-detail-recipe-steps-timeline">
                    {props.recipe.steps.map((step, index) => {
                      const rawTitle = step.title?.trim() || '';
                      const bodyText = (step.summary || step.text || '').trim();
                      const showStepTitle = Boolean(rawTitle && rawTitle !== bodyText);
                      const hasDuration = Boolean(step.estimated_minutes && step.estimated_minutes > 0);
                      const stepTip = step.tip?.trim() || '';
                      return (
                        <div key={step.id || `${props.recipe?.id}-step-${index}`} className="food-detail-recipe-timeline-item">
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
            </div>
          ) : null}

          {/* TAB 3: RECORDS */}
          <div
            id={`${tabsBaseId}-panel-records`}
            role="tabpanel"
            aria-labelledby={`${tabsBaseId}-tab-records`}
            className="food-detail-tabpanel"
            hidden={activeTab !== 'records'}
          >
            {revertBannerNode}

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
                <span>{props.usage.count > 0 ? `共 ${props.usage.count} 次 · 最近 ${lastDateLabel ?? '还没有记录'}` : '还没有记录'}</span>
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
          </div>
        </WorkspaceDrawer>
      </WorkspaceOverlayFrame>

      {photoPreviewOpen && coverUrl ? (
        <WorkspaceOverlayFrame
          portal
          rootClassName="food-detail-lightbox-root"
          onClose={() => setPhotoPreviewOpen(false)}
          closeOnBackdrop
        >
          <section
            className="food-detail-lightbox-panel workspace-overlay-panel"
            data-workspace-overlay-panel="true"
            role="dialog"
            aria-modal="true"
            aria-label={`${props.food.name} 大图预览`}
            onClick={(event) => event.stopPropagation()}
          >
            <header className="food-detail-lightbox-head">
              <h4>{props.food.name}</h4>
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
                srcSet={buildMediaSrcSet(props.coverAsset)}
                sizes={buildMediaSizes('hero')}
                fallbackSrc={coverUrl}
                loading="eager"
                alt={props.food.name}
              />
            </div>
          </section>
        </WorkspaceOverlayFrame>
      ) : null}
    </>
  );
}
