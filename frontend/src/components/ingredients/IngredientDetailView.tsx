import { useEffect, useMemo, useState, type KeyboardEvent, type ReactNode } from 'react';
import type { Ingredient, Recipe } from '../../api/types';
import { isApiError } from '../../api/request';
import { resolveAssetUrl } from '../../lib/assets';
import { businessDateKey } from '../../lib/date';
import { tracksIngredientQuantity } from '../../lib/ingredientTracking';
import { formatDateTime } from '../../lib/ui';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { ActionButton, WorkspaceSubpageShell } from '../ui-kit';
import {
  buildIngredientBatchViewModels,
  buildIngredientRuleRows,
  buildIngredientStockSpotlight,
  buildRelatedRecipeCards,
  getIngredientStorageTone,
  resolvePresenceQuickValue,
  type PresenceQuickAvailability,
} from './ingredientDetailPresentationModel';
import type { IngredientSummaryViewModel } from './workspaceModel';

type DetailMetricItem = {
  label: string;
  value: string;
  tone: string;
  icon: string;
};

export type IngredientDetailViewProps = {
  activePanelBackLabel: string;
  detailStorageLabel: string;
  detailMetricItems: DetailMetricItem[];
  selectedIngredient: IngredientSummaryViewModel;
  recipes: Recipe[];
  inMobileDrawer?: boolean;
  externalArchiveError?: string | null;
  goBackToWorkspace: () => void;
  openInventoryOverlay: (ingredientId?: string) => void;
  openConsumeOverlay: (ingredientId: string) => void;
  openShoppingOverlay: (options?: { ingredient?: Ingredient; reason?: string }) => void;
  openEditView: (ingredient: Ingredient) => void;
  onHandleAlert?: (ingredientId: string) => void;
  onUpdatePresenceAvailability?: (availability: PresenceQuickAvailability) => Promise<void>;
  isUpdatingPresence?: boolean;
  onArchiveIngredient?: (ingredient: Ingredient) => Promise<unknown> | void;
  onRestoreIngredient?: (ingredient: Ingredient) => Promise<unknown> | void;
  isArchivingIngredient?: boolean;
  renderIcon: (name: string) => ReactNode;
  formatExpiryRuleLabel: (ingredient: Ingredient) => string;
  formatLowStockRuleLabel: (ingredient: Ingredient) => string;
};

const PRESENCE_OPTIONS: Array<{
  value: PresenceQuickAvailability;
  label: string;
  dotTone: 'success' | 'warning' | 'danger';
  hint: string;
  mobileHint: string;
}> = [
  { value: 'sufficient', label: '充足', dotTone: 'success', hint: '家里够用，正常做菜', mobileHint: '家里够用' },
  { value: 'low', label: '少量', dotTone: 'warning', hint: '剩余不多，记得补货', mobileHint: '剩余不多' },
  { value: 'absent', label: '用完', dotTone: 'danger', hint: '家里没有，建议采购', mobileHint: '建议补货' },
];

export function IngredientDetailView(props: IngredientDetailViewProps) {
  const { selectedIngredient, inMobileDrawer = false } = props;
  const ingredient = selectedIngredient.ingredient;
  const [archiveError, setArchiveError] = useState<string | null>(null);
  const [isArchivePending, setIsArchivePending] = useState(false);

  useEffect(() => {
    setArchiveError(null);
    setIsArchivePending(false);
  }, [ingredient.id]);

  const isArchived = Boolean(ingredient.archived_at);
  const isArchiveBusy = Boolean(props.isArchivingIngredient || isArchivePending);
  const visibleArchiveError = props.externalArchiveError || archiveError;
  const imageUrl = resolveAssetUrl(ingredient.image?.url);
  const tracksQuantity = tracksIngredientQuantity(ingredient);
  const activeBatchesCount = selectedIngredient.availableInventoryItems.length;
  const totalBatchesCount = selectedIngredient.inventoryItems.length;
  const isOutOfStock = activeBatchesCount === 0;
  const hasExpiryAlert = selectedIngredient.alerts.some((alert) => alert.kind === 'expiry');
  const alertBannerTone = selectedIngredient.alerts.some((alert) => alert.tone === 'danger')
    ? 'danger'
    : 'warning';
  const currentPresenceValue = resolvePresenceQuickValue(selectedIngredient);
  const storageLabel = selectedIngredient.primaryStorage || ingredient.default_storage || '常温';
  const storageTone = getIngredientStorageTone(storageLabel);
  const defaultUnit = ingredient.default_unit || '个';
  const todayReferenceDate = businessDateKey();

  const spotlight = useMemo(
    () => buildIngredientStockSpotlight(selectedIngredient),
    [selectedIngredient],
  );
  const batches = useMemo(
    () => buildIngredientBatchViewModels(selectedIngredient, todayReferenceDate),
    [selectedIngredient, todayReferenceDate],
  );
  const ruleRows = useMemo(
    () =>
      buildIngredientRuleRows(
        ingredient,
        props.formatExpiryRuleLabel,
        props.formatLowStockRuleLabel,
      ),
    [ingredient, props.formatExpiryRuleLabel, props.formatLowStockRuleLabel],
  );
  const recipeCards = useMemo(
    () => buildRelatedRecipeCards(selectedIngredient, props.recipes, resolveAssetUrl),
    [selectedIngredient, props.recipes],
  );

  async function handleRestore() {
    if (!props.onRestoreIngredient || isArchiveBusy) return;
    setArchiveError(null);
    setIsArchivePending(true);
    try {
      await props.onRestoreIngredient(ingredient);
    } catch (reason) {
      const message =
        isApiError(reason) && reason.detail
          ? reason.detail
          : reason instanceof Error && reason.message.trim()
            ? reason.message
            : '恢复食材失败，请刷新后重试';
      setArchiveError(message);
    } finally {
      setIsArchivePending(false);
    }
  }

  function handleSelectPresence(nextValue: PresenceQuickAvailability) {
    if (props.isUpdatingPresence || !props.onUpdatePresenceAvailability) return;
    if (selectedIngredient.inventoryState && nextValue === currentPresenceValue) {
      return;
    }
    void props.onUpdatePresenceAvailability(nextValue);
  }

  function handlePresenceKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft' && event.key !== 'ArrowDown' && event.key !== 'ArrowUp') {
      return;
    }
    event.preventDefault();
    const delta = event.key === 'ArrowRight' || event.key === 'ArrowDown' ? 1 : -1;
    const nextOption = PRESENCE_OPTIONS[(index + delta + PRESENCE_OPTIONS.length) % PRESENCE_OPTIONS.length]!;
    handleSelectPresence(nextOption.value);
  }

  const presenceSwitcher =
    !tracksQuantity && !isArchived && props.onUpdatePresenceAvailability ? (
      <div
        className={`ingredient-detail-presence-switcher${inMobileDrawer ? ' is-mobile' : ''}`}
        role="radiogroup"
        aria-label="切换调料库存状态"
      >
        {PRESENCE_OPTIONS.map((option, index) => {
          const isSelected = currentPresenceValue === option.value;
          return (
            <button
              key={option.value}
              type="button"
              role="radio"
              aria-checked={isSelected}
              disabled={Boolean(props.isUpdatingPresence)}
              className={[
                'ingd-presence-tile',
                isSelected ? `is-selected selected-${option.value}` : '',
              ]
                .filter(Boolean)
                .join(' ')}
              onClick={() => handleSelectPresence(option.value)}
              onKeyDown={(event) => handlePresenceKeyDown(event, index)}
            >
              <span className="ingd-presence-tile-top">
                <span className="ingd-presence-tile-label">
                  <span className={`ingd-status-dot tone-${option.dotTone}`} aria-hidden="true" />
                  {option.label}
                </span>
                {!inMobileDrawer ? (
                  <span className="ingd-presence-check" aria-hidden="true">
                    {isSelected ? props.renderIcon('check') : null}
                  </span>
                ) : null}
              </span>
              <span className="ingd-presence-tile-hint">
                {inMobileDrawer ? option.mobileHint : option.hint}
              </span>
            </button>
          );
        })}
      </div>
    ) : null;

  const alertBanner =
    selectedIngredient.alerts.length > 0 ? (
      <section
        className={`ingredient-detail-alert-banner tone-${alertBannerTone}`}
        aria-label="库存提醒"
      >
        <div className="ingd-alert-left">
          <span className="ingredient-detail-alert-banner-icon" aria-hidden="true">
            {props.renderIcon('bell')}
          </span>
          <div className="ingd-alert-copy">
            <h3>有 {selectedIngredient.alerts.length} 条库存提醒需要优先处理</h3>
            <div className="ingredient-detail-alert-pills">
              {selectedIngredient.alerts.map((alert) => (
                <div key={alert.id} className={`ingredient-detail-alert-pill tone-${alert.tone}`}>
                  <strong>{alert.title}</strong>
                  <span>{alert.detail}</span>
                </div>
              ))}
            </div>
          </div>
        </div>
        {hasExpiryAlert && props.onHandleAlert ? (
          <ActionButton
            tone={alertBannerTone === 'danger' ? 'danger-soft' : 'warning-soft'}
            size={inMobileDrawer ? 'default' : 'compact'}
            type="button"
            className="ingredient-detail-alert-action"
            onClick={() => props.onHandleAlert?.(ingredient.id)}
          >
            处理到期提醒
          </ActionButton>
        ) : null}
      </section>
    ) : null;

  const batchesContent =
    batches.length > 0 ? (
      <div className="ingd-batch-list">
        {batches.map((batch) => {
          const showFooterActions =
            (batch.canConsume && !isArchived) || (batch.canHandleExpiry && Boolean(props.onHandleAlert));
          const actionCount =
            Number(batch.canConsume && !isArchived) +
            Number(batch.canHandleExpiry && Boolean(props.onHandleAlert));

          return (
            <article
              key={batch.item.id}
              className={`inventory-card inventory-card-rich tone-${batch.tone}`}
            >
              <div className="ingd-batch-top">
                <div className="ingd-batch-qty-group">
                  <h3 className="ingd-batch-qty">剩余 {batch.remainingLabel}</h3>
                  <span className="ingd-batch-origin">{batch.originLabel}</span>
                </div>
                <div className="ingd-batch-badges">
                  <span className="ingd-pill tone-neutral">
                    {batch.item.storage_location || storageLabel}
                  </span>
                  <span className={`ingd-pill tone-${batch.badgeTone} badge-tone-${batch.tone}`}>
                    {batch.statusLabel}
                  </span>
                </div>
              </div>

              <div className="ingd-progress-track" aria-hidden="true">
                <div
                  className={`ingd-progress-fill tone-${batch.badgeTone}`}
                  style={{ width: `${batch.percent}%` }}
                />
              </div>

              <div className="ingd-batch-bottom">
                <p className="ingd-batch-meta">{batch.metaLine}</p>
                {showFooterActions ? (
                  <div
                    className={`inventory-card-rich-footer${inMobileDrawer && actionCount === 1 ? ' is-single' : ''}`}
                  >
                    {batch.canConsume && !isArchived ? (
                      <button
                        type="button"
                        className="inventory-card-quick-consume-btn"
                        onClick={() => props.openConsumeOverlay(ingredient.id)}
                      >
                        记录用量
                      </button>
                    ) : null}
                    {batch.canHandleExpiry && props.onHandleAlert ? (
                      <button
                        type="button"
                        className="inventory-card-handle-expiry-btn"
                        onClick={() => props.onHandleAlert?.(ingredient.id)}
                      >
                        处理到期批次
                      </button>
                    ) : null}
                  </div>
                ) : null}
              </div>
            </article>
          );
        })}
      </div>
    ) : !tracksQuantity ? (
      isArchived ? (
        <div className="ingd-empty-box">
          <div className="ingd-empty-copy">
            <strong>归档状态下暂不更新库存</strong>
            <span>点击「恢复食材」即可重新切换库存状态。</span>
          </div>
        </div>
      ) : null
    ) : (
      <div className="ingd-empty-box">
        <div className="ingd-empty-copy">
          <strong>还没有可用库存批次</strong>
          <span>
            {inMobileDrawer
              ? '点击底部「补货」记录数量与保质期。'
              : '记录首批入库后，会自动追踪剩余量、保质期倒计时和日常用量。'}
          </span>
        </div>
        {!inMobileDrawer && !isArchived ? (
          <ActionButton
            tone="soft"
            type="button"
            className="ingd-empty-action"
            onClick={() => props.openInventoryOverlay(ingredient.id)}
          >
            <span className="ingredient-detail-button-icon" aria-hidden="true">
              {props.renderIcon('plus')}
            </span>
            记录第一批库存
          </ActionButton>
        ) : null}
      </div>
    );

  const recipesSection = (
    <section className="ingd-card">
      <div className="ingd-card-head">
        <div>
          <h2 className="ingd-card-title">相关菜谱</h2>
          {!inMobileDrawer ? (
            <p className="ingd-card-desc">做这些菜时会用到「{ingredient.name}」</p>
          ) : null}
        </div>
        <span className="ingd-pill tone-neutral">{recipeCards.length} 道</span>
      </div>
      {recipeCards.length > 0 ? (
        <div className={`ingd-recipe-grid${inMobileDrawer ? ' is-mobile' : ''}`}>
          {recipeCards.map((recipe) => (
            <article key={recipe.id} className="ingd-recipe-item">
              <MediaWithPlaceholder
                className="ingd-recipe-thumb"
                src={recipe.imageUrl}
                alt={recipe.title}
              />
              <div className="ingd-recipe-body">
                <h3 className="ingd-recipe-title">{recipe.title}</h3>
                <div className="ingd-recipe-meta">
                  {recipe.amountLabel ? (
                    <span className="ingd-recipe-amount">{recipe.amountLabel}</span>
                  ) : null}
                  <span>{recipe.metaLabel}</span>
                </div>
              </div>
            </article>
          ))}
        </div>
      ) : (
        <div className="ingd-empty-box is-compact">
          <div className="ingd-empty-copy">
            <strong>还没有相关菜谱</strong>
            <span>新建菜谱时添加这项食材，就会自动显示在这里。</span>
          </div>
        </div>
      )}
    </section>
  );

  const rulesList = (
    <div className="ingd-rule-list">
      {ruleRows.map((rule) => (
        <div key={rule.key} className="ingd-rule-row">
          <span
            className={`ingd-rule-icon${rule.tone ? ` tone-${rule.tone}` : ''}`}
            aria-hidden="true"
          >
            {props.renderIcon(rule.icon)}
          </span>
          <div className="ingd-rule-copy">
            <span className="ingd-rule-label">{rule.label}</span>
            <span className="ingd-rule-detail">{rule.detail}</span>
          </div>
          <span className={`ingd-rule-value${rule.muted ? ' is-muted' : ''}`}>
            {rule.value}
          </span>
        </div>
      ))}
    </div>
  );

  const storageLocationsText =
    selectedIngredient.storageLocations.join('、') || ingredient.default_storage || '常温';

  /* ==================== MOBILE DRAWER PRESENTATION ==================== */
  if (inMobileDrawer) {
    const showTrackedUtilityStrip = !isArchived && tracksQuantity && !isOutOfStock;

    return (
      <WorkspaceSubpageShell className="ingredients-workspace-subpage ingredients-detail-page is-mobile-drawer">
        {visibleArchiveError ? (
          <div className="ingredient-detail-archive-error" role="alert">
            <span>{visibleArchiveError}</span>
          </div>
        ) : null}

        {isArchived ? (
          <div className="ingd-archived-banner">
            <span>该食材已归档，当前仅作历史参考；恢复后将重新参与库存管理。</span>
          </div>
        ) : null}

        {/* 1. Compact 76x76 1:1 Snapshot Card */}
        <article className="ingd-mobile-snapshot">
          <div className="ingd-mobile-photo">
            <MediaWithPlaceholder
              className="ingd-photo-img"
              src={imageUrl}
              alt={ingredient.name}
            />
          </div>
          <div className="ingd-mobile-snapshot-right">
            <div className="ingd-mobile-snapshot-top">
              <div className="ingd-mobile-stock-group">
                <span className="ingd-mobile-stock-label">{spotlight.eyebrow}</span>
                <strong className={`ingd-mobile-stock-value tone-${spotlight.tone}`}>
                  {spotlight.value}
                </strong>
              </div>
              {!isArchived && !showTrackedUtilityStrip ? (
                <button
                  type="button"
                  className="ingd-mobile-edit-pill"
                  onClick={() => props.openEditView(ingredient)}
                  aria-label="编辑食材信息"
                >
                  <span className="ingredient-detail-button-icon" aria-hidden="true">
                    {props.renderIcon('edit')}
                  </span>
                  编辑
                </button>
              ) : (
                <span className={`ingd-pill tone-${spotlight.pillTone}`}>{spotlight.pill}</span>
              )}
            </div>
            <p className="ingd-mobile-stock-sub">{spotlight.sub}</p>
          </div>
          {ingredient.notes ? (
            <p className="ingd-mobile-note">{ingredient.notes}</p>
          ) : !isArchived ? (
            <button
              type="button"
              className="ingd-mobile-note is-empty"
              onClick={() => props.openEditView(ingredient)}
            >
              还没有备注，点这里补充品牌偏好或保存贴士
            </button>
          ) : null}
        </article>

        {/* Secondary Utility Strip for Stocked Quantity-Tracked Ingredients */}
        {showTrackedUtilityStrip ? (
          <div className="ingd-mobile-utility-strip">
            <ActionButton
              tone="secondary"
              type="button"
              className="ingd-mobile-utility-btn"
              onClick={() =>
                props.openShoppingOverlay({
                  ingredient,
                  reason: '库存偏低，准备补货',
                })
              }
            >
              <span className="ingredient-detail-button-icon" aria-hidden="true">
                {props.renderIcon('shopping')}
              </span>
              加入采购清单
            </ActionButton>
            <ActionButton
              tone="secondary"
              type="button"
              className="ingd-mobile-utility-btn"
              onClick={() => props.openEditView(ingredient)}
            >
              <span className="ingredient-detail-button-icon" aria-hidden="true">
                {props.renderIcon('edit')}
              </span>
              编辑食材信息
            </ActionButton>
          </div>
        ) : null}

        {alertBanner}

        {/* 2. Primary Task: Inventory */}
        <section className="ingd-card">
          <div className="ingd-card-head">
            <h2 className="ingd-card-title">
              {tracksQuantity ? '库存批次' : '切换库存状态'}
            </h2>
            <span className="ingd-card-sub">
              {tracksQuantity ? `共 ${totalBatchesCount} 批` : '点一下即时更新'}
            </span>
          </div>
          {presenceSwitcher}
          {batchesContent}
        </section>

        {/* 3. Related Recipes */}
        {recipesSection}

        {/* 4. Compact Rules + Archive Info */}
        <section className="ingd-card">
          <div className="ingd-card-head">
            <h2 className="ingd-card-title">补货规则与档案</h2>
            {!isArchived ? (
              <button
                type="button"
                className="ingd-card-link"
                onClick={() => props.openEditView(ingredient)}
              >
                编辑 ›
              </button>
            ) : null}
          </div>
          {rulesList}
          <div className="ingd-mobile-meta-footer">
            <div className="ingd-meta-row">
              <span>添加时间</span>
              <strong>{formatDateTime(ingredient.created_at)}</strong>
            </div>
            <div className="ingd-meta-row">
              <span>最近更新</span>
              <strong>{formatDateTime(selectedIngredient.latestUpdatedAt || ingredient.updated_at)}</strong>
            </div>
            <div className="ingd-meta-row">
              <span>存放位置</span>
              <strong>{storageLocationsText}</strong>
            </div>
            <div className="ingd-meta-row">
              <span>盘点确认</span>
              <strong>{selectedIngredient.confirmationLabel}</strong>
            </div>
          </div>
        </section>
      </WorkspaceSubpageShell>
    );
  }

  /* ==================== DESKTOP & TABLET SUBPAGE PRESENTATION ==================== */
  return (
    <WorkspaceSubpageShell className="ingredients-workspace-subpage ingredients-detail-page">
      {/* 1. Slim Top Navigation & Page-Level Action Bar */}
      <header className="ingd-topbar">
        <button
          className="workspace-back-link ingredient-detail-back"
          type="button"
          onClick={props.goBackToWorkspace}
          aria-label="返回食材库"
        >
          <span className="ingredient-detail-back-arrow" aria-hidden="true">←</span>
          <span className="ingredient-detail-back-label">{props.activePanelBackLabel}</span>
        </button>

        <div className="ingredient-detail-primary-actions">
          {isArchived ? (
            props.onRestoreIngredient ? (
              <ActionButton
                tone="primary"
                type="button"
                className="ingredient-detail-restore-action"
                disabled={isArchiveBusy}
                onClick={() => void handleRestore()}
              >
                {isArchiveBusy ? '恢复中…' : '恢复食材'}
              </ActionButton>
            ) : null
          ) : (
            <>
              <ActionButton
                tone="tertiary"
                type="button"
                className="ingredient-detail-edit-action"
                onClick={() => props.openEditView(ingredient)}
              >
                <span className="ingredient-detail-button-icon" aria-hidden="true">
                  {props.renderIcon('edit')}
                </span>
                编辑信息
              </ActionButton>

              <ActionButton
                tone="secondary"
                type="button"
                className="ingredient-detail-shopping-action"
                onClick={() =>
                  props.openShoppingOverlay({
                    ingredient,
                    reason: '库存偏低，准备补货',
                  })
                }
              >
                <span className="ingredient-detail-button-icon" aria-hidden="true">
                  {props.renderIcon('shopping')}
                </span>
                加入采购清单
              </ActionButton>

              {tracksQuantity ? (
                <ActionButton
                  tone="secondary"
                  type="button"
                  className="ingredient-detail-consume-action"
                  onClick={() => props.openConsumeOverlay(ingredient.id)}
                  disabled={isOutOfStock}
                >
                  <span className="ingredient-detail-button-icon" aria-hidden="true">
                    {props.renderIcon('check')}
                  </span>
                  记录用量
                </ActionButton>
              ) : null}

              <ActionButton
                tone="primary"
                type="button"
                className="ingredient-detail-restock-action"
                onClick={() => props.openInventoryOverlay(ingredient.id)}
              >
                <span className="ingredient-detail-button-icon" aria-hidden="true">
                  {props.renderIcon('plus')}
                </span>
                {tracksQuantity ? '补货' : '更新库存'}
              </ActionButton>
            </>
          )}
        </div>
      </header>

      {visibleArchiveError ? (
        <div className="ingredient-detail-archive-error" role="alert">
          <span>{visibleArchiveError}</span>
        </div>
      ) : null}

      {isArchived ? (
        <div className="ingd-archived-banner">
          <span>该食材已归档，当前仅作历史参考；恢复后将重新参与库存管理与菜谱关联。</span>
        </div>
      ) : null}

      {/* 2. Unified Identity & Live Stock Hero Card */}
      <article className="ingd-hero">
        <div className="ingd-photo">
          <MediaWithPlaceholder
            className="ingd-photo-img"
            src={imageUrl}
            alt={ingredient.name}
          />
        </div>

        <div className="ingd-identity">
          <div className="ingd-title-row">
            <h2 className="ingd-title">{ingredient.name}</h2>
            {isArchived ? <span className="ingd-pill tone-neutral">已归档</span> : null}
            <span className="ingd-pill tone-neutral">
              {ingredient.category || '未分类食材'}
            </span>
            <span className={`ingd-pill tone-storage-${storageTone}`}>
              {storageLabel}
            </span>
          </div>

          {ingredient.notes ? (
            <p className="ingd-note">{ingredient.notes}</p>
          ) : !isArchived ? (
            <button
              type="button"
              className="ingd-note-empty"
              onClick={() => props.openEditView(ingredient)}
            >
              + 添加备注（常用品牌、挑选或存放小贴士）
            </button>
          ) : (
            <p className="ingd-note is-muted">没有备注信息。</p>
          )}

          <div className="ingd-inline-meta">
            <span>
              默认单位 <strong>{defaultUnit}</strong>
            </span>
            <span aria-hidden="true">·</span>
            <span>
              相关菜谱 <strong>{recipeCards.length} 道</strong>
            </span>
            <span aria-hidden="true">·</span>
            <span>
              记录方式 <strong>{tracksQuantity ? '按数量批次' : '仅记有无'}</strong>
            </span>
          </div>
        </div>

        <div className="ingd-stock-spotlight" aria-label="实时库存状态">
          <div className="ingd-spotlight-eyebrow">
            <span>{spotlight.eyebrow}</span>
            <span className={`ingd-pill is-compact tone-${spotlight.pillTone}`}>
              {spotlight.pill}
            </span>
          </div>
          <strong className={`ingd-spotlight-value tone-${spotlight.tone}`}>
            {spotlight.value}
          </strong>
          <span className="ingd-spotlight-sub">{spotlight.sub}</span>
        </div>
      </article>

      {/* 3. Active Alert Banner */}
      {alertBanner}

      {/* 4. Asymmetric Balanced Two-Column Grid */}
      <div className="ingd-workspace-grid">
        <div className="ingd-col">
          <section className="ingd-card">
            <div className="ingd-card-head">
              <div>
                <h2 className="ingd-card-title">
                  {tracksQuantity ? '库存批次' : '当前库存状态'}
                </h2>
                <p className="ingd-card-desc">
                  {tracksQuantity
                    ? totalBatchesCount > 0
                      ? `共 ${totalBatchesCount} 批库存（${activeBatchesCount} 批可用）`
                      : '入库后会在此按批次跟踪余量与到期日'
                    : '常备调料无需精确称重，点一下即可同步家里余量'}
                </p>
              </div>
              {tracksQuantity && totalBatchesCount > 0 ? (
                <span className="ingd-pill tone-neutral">{activeBatchesCount} 批可用</span>
              ) : null}
            </div>
            {presenceSwitcher}
            {batchesContent}
          </section>

          {recipesSection}
        </div>

        <div className="ingd-col">
          <section className="ingd-card">
            <div className="ingd-card-head">
              <div>
                <h2 className="ingd-card-title">补货默认规则</h2>
                <p className="ingd-card-desc">补充库存时自动带出的设置</p>
              </div>
              {!isArchived ? (
                <button
                  type="button"
                  className="ingd-card-link"
                  onClick={() => props.openEditView(ingredient)}
                >
                  修改规则 ›
                </button>
              ) : null}
            </div>
            {rulesList}
          </section>

          <section className="ingd-meta-card" aria-label="档案信息">
            <div className="ingd-meta-head">档案信息</div>
            <div className="ingd-meta-rows">
              <div className="ingd-meta-row">
                <span>添加时间</span>
                <strong>{formatDateTime(ingredient.created_at)}</strong>
              </div>
              <div className="ingd-meta-row">
                <span>最近更新</span>
                <strong>{formatDateTime(selectedIngredient.latestUpdatedAt || ingredient.updated_at)}</strong>
              </div>
              <div className="ingd-meta-row">
                <span>存放位置</span>
                <strong>{storageLocationsText}</strong>
              </div>
              <div className="ingd-meta-row">
                <span>盘点确认</span>
                <strong>{selectedIngredient.confirmationLabel}</strong>
              </div>
            </div>
          </section>
        </div>
      </div>
    </WorkspaceSubpageShell>
  );
}
