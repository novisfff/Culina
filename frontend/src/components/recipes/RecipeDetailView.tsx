import { useEffect, useState } from 'react';
import type { Member } from '../../api/types/food';
import { ActionButton, Badge, ConfirmDialog, StatusBadge, WorkspaceSubpageShell } from '../ui-kit';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { formatDate, formatDateTime, MEAL_TYPE_LABELS } from '../../lib/ui';
import { isApiError } from '../../api/request';
import { RecipeCover, RecipeUiIcon } from './RecipeWorkspaceCards';
import { SHOW_RECIPE_PLAN_MANAGEMENT } from './RecipeWorkspaceOptions';
import { getRecipeStepSummary, getRecipeStepTitle, resolveIngredientImageUrl } from './RecipeWorkspaceModel';
import { DIFFICULTY_LABELS, type RecipeCardViewModel } from './workspaceModel';

function resolveAvailabilityTone(availability: RecipeCardViewModel['availability']) {
  if (availability === 'ready') return 'success' as const;
  if (availability === 'partial') return 'warning' as const;
  return 'danger' as const;
}

function resolveCreatorLabel(createdBy: string | null | undefined, members?: Member[]) {
  const normalized = createdBy?.trim();
  if (!normalized) return '家庭成员';
  const matched = members?.find((member) => member.id === normalized);
  if (matched) {
    return matched.display_name?.trim() || matched.username?.trim() || '家庭成员';
  }
  return /^[0-9a-f-]{16,}$/i.test(normalized) || normalized.startsWith('user-') ? '家庭成员' : normalized;
}

type RecipeDetailViewProps = {
  selectedCard: RecipeCardViewModel;
  selectedReadyCount: number;
  selectedIngredientCount: number;
  selectedShortageCount: number;
  selectedRecentCookLog: RecipeCardViewModel['recipe']['cook_logs'][number] | null;
  selectedRecipePlanItems: Array<{ id: string }>;
  members?: Member[];
  isCreatingShopping?: boolean;
  isDeletingRecipe?: boolean;
  isArchivingRecipe?: boolean;
  isRevertingCookLog?: boolean;
  compactHeader?: boolean;
  showPlanAction?: boolean;
  showShoppingAction?: boolean;
  showEditAction?: boolean;
  showDeleteAction?: boolean;
  showHeroTitle?: boolean;
  backLabel?: string;
  onBack: () => void;
  onCook: (card: RecipeCardViewModel) => void;
  onPlan: (card: RecipeCardViewModel) => void;
  onShopping: (card: RecipeCardViewModel) => void;
  onEdit: (card: RecipeCardViewModel) => void;
  onDelete: () => Promise<void> | void;
  onArchive?: () => Promise<unknown> | void;
  onRestore?: () => Promise<unknown> | void;
  onRevertCookLog?: (cookLogId: string) => Promise<unknown> | void;
};

const PERMANENT_REVERT_BLOCK_CODES = new Set([
  'recipe_cook_revert_expired',
  'recipe_cook_not_revertible',
  'recipe_cook_revert_forbidden',
  'recipe_cook_log_not_found',
  'recipe_cook_inventory_changed',
  'recipe_cook_target_changed',
]);

function extractDetailApiErrorCode(reason: unknown): string | null {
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

export function RecipeDetailView({
  selectedCard,
  selectedReadyCount,
  selectedIngredientCount,
  selectedShortageCount,
  selectedRecentCookLog,
  selectedRecipePlanItems,
  members,
  isCreatingShopping,
  isDeletingRecipe,
  isArchivingRecipe,
  isRevertingCookLog,
  compactHeader = false,
  showPlanAction = false,
  showShoppingAction = true,
  showEditAction = true,
  showDeleteAction = true,
  showHeroTitle = true,
  backLabel = '返回菜谱',
  onBack,
  onCook,
  onPlan,
  onShopping,
  onEdit,
  onDelete,
  onArchive,
  onRestore,
  onRevertCookLog,
}: RecipeDetailViewProps) {
  const [revertError, setRevertError] = useState<string | null>(null);
  const [revertNotice, setRevertNotice] = useState<string | null>(null);
  const [revertingCookLogId, setRevertingCookLogId] = useState<string | null>(null);
  const [blockedCookLogIds, setBlockedCookLogIds] = useState<Record<string, boolean>>({});
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [confirmArchiveOpen, setConfirmArchiveOpen] = useState(false);
  const [archiveError, setArchiveError] = useState<string | null>(null);
  const [isArchivePending, setIsArchivePending] = useState(false);

  const isArchived = Boolean(selectedCard.recipe.archived_at);
  const isAvailabilityKnown = selectedCard.availabilityKnown ?? true;
  const isAvailabilityReady = isAvailabilityKnown && selectedCard.availability === 'ready';
  const isArchiveBusy = Boolean(isArchivingRecipe || isArchivePending);
  const allCookLogs = selectedCard.recipe.cook_logs ?? [];
  const hasAnyServerRevertible = allCookLogs.some((log) => Boolean(log.can_revert && log.revertible_until));

  useEffect(() => {
    setRevertError(null);
    setRevertNotice(null);
    setConfirmArchiveOpen(false);
    setArchiveError(null);
    setIsArchivePending(false);
  }, [selectedCard.recipe.id]);

  useEffect(() => {
    if (!hasAnyServerRevertible) return;
    const timer = window.setInterval(() => setNowMs(Date.now()), 15_000);
    return () => window.clearInterval(timer);
  }, [hasAnyServerRevertible]);

  function isCookLogRevertible(log: RecipeCardViewModel['recipe']['cook_logs'][number] | null | undefined): boolean {
    if (!log || !onRevertCookLog) return false;
    if (log.status === 'reverted' || !log.can_revert || blockedCookLogIds[log.id]) return false;
    const deadlineMs = log.revertible_until ? Date.parse(log.revertible_until) : Number.NaN;
    return !Number.isNaN(deadlineMs) && deadlineMs >= nowMs;
  }

  const canRevertRecentCook = isCookLogRevertible(selectedRecentCookLog);
  const otherRevertibleCookLogs = allCookLogs.filter(
    (log) => log.id !== selectedRecentCookLog?.id && isCookLogRevertible(log),
  );

  async function handleRevertCookLog(cookLogId: string) {
    if (!onRevertCookLog || isRevertingCookLog || revertingCookLogId) return;
    setRevertError(null);
    setRevertNotice(null);
    setRevertingCookLogId(cookLogId);
    try {
      await onRevertCookLog(cookLogId);
      setRevertNotice('已撤销本次做菜，库存扣减、餐食记录与关联计划已还原。');
    } catch (reason) {
      const errorCode = extractDetailApiErrorCode(reason);
      if (errorCode && PERMANENT_REVERT_BLOCK_CODES.has(errorCode)) {
        setBlockedCookLogIds((current) => ({ ...current, [cookLogId]: true }));
      }
      const message =
        isApiError(reason) && reason.detail
          ? reason.detail
          : reason instanceof Error && reason.message
            ? reason.message
            : '撤销失败，请刷新后重试';
      setRevertError(message);
    } finally {
      setRevertingCookLogId(null);
    }
  }
  async function handleConfirmArchiveRecipe() {
    if (!onArchive || isArchiveBusy) return;
    setArchiveError(null);
    setIsArchivePending(true);
    try {
      await onArchive();
      setConfirmArchiveOpen(false);
    } catch (reason) {
      const message =
        isApiError(reason) && reason.detail
          ? reason.detail
          : reason instanceof Error && reason.message
            ? reason.message
            : '归档菜谱失败，请先完成或移除关联计划后重试';
      setArchiveError(message);
      setConfirmArchiveOpen(false);
    } finally {
      setIsArchivePending(false);
    }
  }

  async function handleRestoreRecipe() {
    if (!onRestore || isArchiveBusy) return;
    setArchiveError(null);
    setIsArchivePending(true);
    try {
      await onRestore();
    } catch (reason) {
      const message =
        isApiError(reason) && reason.detail
          ? reason.detail
          : reason instanceof Error && reason.message
            ? reason.message
            : '恢复菜谱失败，请刷新后重试';
      setArchiveError(message);
    } finally {
      setIsArchivePending(false);
    }
  }

  return (
        <WorkspaceSubpageShell className="recipe-detail-subpage">
          {!compactHeader && (
            <div className="recipe-detail-topbar">
              <button className="workspace-back-link recipe-detail-back-link" type="button" onClick={() => onBack()}>
                <RecipeUiIcon name="chevronLeft" />
                {backLabel}
              </button>
              <StatusBadge tone={isArchived ? 'neutral' : resolveAvailabilityTone(selectedCard.availability)}>
                {isArchived ? '已归档' : selectedCard.availabilityLabel}
              </StatusBadge>
            </div>
          )}

          <section className="recipe-detail-hero-panel">
            {showHeroTitle && (
              <div className="recipe-detail-title-block">
                <p className="eyebrow">菜谱信息</p>
                <h2>{selectedCard.recipe.title}</h2>
                <p className="recipe-detail-meta-line">
                  {selectedCard.recipe.prep_minutes} 分钟 · {selectedCard.recipe.servings} 人份 · {selectedCard.availabilityLabel}
                </p>
              </div>
            )}

            <div className="recipe-detail-hero-grid">
              <RecipeCover card={selectedCard} className="recipe-detail-cover" />
              <div className="recipe-detail-hero-copy">
                <p>{selectedCard.recipe.tips || '这份菜谱还没有补充烹饪提示，可以在编辑里记录口味、火候和替换建议。'}</p>
                <div className="recipe-detail-metric-row">
                  <span>
                    <RecipeUiIcon name="clock" />
                    <strong>{selectedCard.recipe.prep_minutes}</strong>
                    分钟
                  </span>
                  <span>
                    <RecipeUiIcon name="users" />
                    <strong>{selectedCard.recipe.servings}</strong>
                    人份
                  </span>
                  <span>
                    <RecipeUiIcon name="signal" />
                    <strong>{DIFFICULTY_LABELS[selectedCard.recipe.difficulty]}</strong>
                    难度
                  </span>
                  <span>
                    <RecipeUiIcon name="reset" />
                    <strong>{selectedCard.mealUsageCount}</strong>
                    次做过
                  </span>
                </div>
                <div className="recipe-detail-actions">
                  {isArchived ? (
                    <>
                      <Badge>已归档</Badge>
                      {onRestore ? (
                        <ActionButton
                          tone="primary"
                          type="button"
                          disabled={isArchiveBusy}
                          onClick={() => void handleRestoreRecipe()}
                        >
                          {isArchiveBusy ? '恢复中…' : '恢复做法'}
                        </ActionButton>
                      ) : null}
                    </>
                  ) : (
                    <>
                      <ActionButton tone="primary" type="button" onClick={() => onCook(selectedCard)}>
                        <RecipeUiIcon name="play" />
                        开始做
                      </ActionButton>
                      {showPlanAction && (
                        <ActionButton tone="secondary" type="button" onClick={() => onPlan(selectedCard)}>
                          <RecipeUiIcon name="calendar" />
                          加入餐食计划
                        </ActionButton>
                      )}
                      {showShoppingAction && (
                        <ActionButton tone="secondary" type="button" onClick={() => onShopping(selectedCard)} disabled={isCreatingShopping}>
                          <RecipeUiIcon name="basket" />
                          加入采购清单
                        </ActionButton>
                      )}
                      {showEditAction && (
                        <ActionButton tone="secondary" type="button" onClick={() => onEdit(selectedCard)}>
                          <RecipeUiIcon name="edit" />
                          编辑
                        </ActionButton>
                      )}
                      {onArchive && (
                        <ActionButton
                          tone="secondary"
                          type="button"
                          disabled={isArchiveBusy}
                          onClick={() => setConfirmArchiveOpen(true)}
                        >
                          归档
                        </ActionButton>
                      )}
                    </>
                  )}
                </div>
                {archiveError ? (
                  <div className="recipe-detail-revert-error" role="alert">
                    {archiveError}
                  </div>
                ) : null}
                <ConfirmDialog
                  open={confirmArchiveOpen}
                  title={`归档「${selectedCard.recipe.title}」？`}
                  description="归档后菜谱及对应家常菜都会从默认列表隐藏，历史做菜与用餐记录保持不变，随时可以恢复。"
                  confirmLabel="确认归档"
                  isSubmitting={isArchiveBusy}
                  onCancel={() => setConfirmArchiveOpen(false)}
                  onConfirm={() => void handleConfirmArchiveRecipe()}
                />
              </div>
            </div>
          </section>

          <div className="recipe-detail-content-grid">
            <div className="recipe-detail-main-column">
              <section className="recipe-detail-section">
                <div className="recipe-detail-section-head">
                  <span><RecipeUiIcon name="basket" /></span>
                  <div>
                    <h3>用料与库存</h3>
                    <p>
                      {!isAvailabilityKnown
                        ? selectedCard.availabilityDetail || '库存状态待更新'
                        : selectedShortageCount > 0
                          ? `当前缺少 ${selectedShortageCount} 项食材`
                          : isAvailabilityReady
                            ? '当前库存已备齐'
                            : selectedCard.availabilityDetail || '库存信息待更新'}
                    </p>
                  </div>
                </div>
                {selectedCard.ingredientAvailability.length > 0 ? (
                  <div className="recipe-detail-ingredient-table">
                    <div className="recipe-detail-ingredient-head">
                      <span>食材与处理</span>
                      <span>需要量</span>
                      <span>备注</span>
                      <span>库存状态</span>
                    </div>
                    {selectedCard.ingredientAvailability.map((item) => (
                      <article key={item.item.id} className="recipe-detail-ingredient-row">
                        <div className="recipe-detail-ingredient-name">
                          <MediaWithPlaceholder
                            src={resolveIngredientImageUrl(item.ingredient, item.item.ingredient_name)}
                            alt={item.item.ingredient_name}
                          />
                          <strong>{item.item.ingredient_name}</strong>
                        </div>
                        <span>{item.item.quantity} {item.item.unit}</span>
                        <span>{item.item.note || '还没有备注'}</span>
                        <StatusBadge tone={!isAvailabilityKnown ? 'neutral' : item.ready ? 'success' : 'warning'} size="compact">
                          {!isAvailabilityKnown
                            ? '待确认'
                            : item.ready
                              ? '已备齐'
                              : item.shortageType === 'presence'
                                ? '需补充'
                                : `缺少 ${item.missingQuantity} ${item.unit}`}
                        </StatusBadge>
                      </article>
                    ))}
                  </div>
                ) : (
                  <p className="subtle">还没有用料。</p>
                )}
              </section>

              <section className="recipe-detail-section">
                <div className="recipe-detail-section-head">
                  <span><RecipeUiIcon name="clipboard" /></span>
                  <div>
                    <h3>做法步骤</h3>
                    <p>按顺序完成关键步骤</p>
                  </div>
                </div>
                <ol className="recipe-detail-step-timeline">
                  {selectedCard.recipe.steps.length > 0 ? selectedCard.recipe.steps.map((step, index) => (
                    <li key={step.id}>
                      <span className="recipe-detail-step-index">{index + 1}</span>
                      <div>
                        <strong>{getRecipeStepTitle(step, index)}</strong>
                        <p>{getRecipeStepSummary(step)}</p>
                        {step.tip ? <small>{step.tip}</small> : null}
                      </div>
                      {step.estimated_minutes ? <Badge>约 {step.estimated_minutes} 分钟</Badge> : null}
                    </li>
                  )) : (
                    <li>
                      <span className="recipe-detail-step-index">1</span>
                      <div>
                        <strong>还没有步骤</strong>
                        <p>可以在编辑里补充烹饪流程。</p>
                      </div>
                    </li>
                  )}
                </ol>
              </section>

              <section className="recipe-detail-section">
                <div className="recipe-detail-section-head">
                  <span><RecipeUiIcon name="sparkle" /></span>
                  <div>
                    <h3>烹饪提示与做菜记录</h3>
                    <p>把口味调整和家人反馈留在这里</p>
                  </div>
                </div>
                <div className="recipe-detail-note-grid">
                  <article>
                    <h4>烹饪提示</h4>
                    <p>{selectedCard.recipe.tips || '还没有额外提示。'}</p>
                  </article>
                  <article>
                    <h4>最近一次反馈</h4>
                    {selectedRecentCookLog ? (
                      <>
                        <p>
                          {formatDate(selectedRecentCookLog.cook_date)} · {selectedRecentCookLog.adjustments || selectedRecentCookLog.result_note || '这次没有额外记录。'}
                        </p>
                        <div className="recipe-detail-note-footer">
                          <span>{MEAL_TYPE_LABELS[selectedRecentCookLog.meal_type]}</span>
                          <Badge>{selectedRecentCookLog.rating ? `${selectedRecentCookLog.rating}/5` : `${selectedRecentCookLog.servings} 人份`}</Badge>
                          {canRevertRecentCook ? (
                            <ActionButton
                              tone="secondary"
                              className="recipe-detail-revert-button"
                              type="button"
                              aria-label={`撤销 ${formatDateTime(selectedRecentCookLog.created_at)} 的本次做菜`}
                              disabled={Boolean(isRevertingCookLog || revertingCookLogId)}
                              onClick={() => {
                                void handleRevertCookLog(selectedRecentCookLog.id);
                              }}
                            >
                              {revertingCookLogId === selectedRecentCookLog.id ? '正在撤销…' : '撤销本次做菜'}
                            </ActionButton>
                          ) : null}
                        </div>
                        {otherRevertibleCookLogs.length > 0 ? (
                          <div className="recipe-detail-revertible-list" aria-label="其他可撤销的做菜记录">
                            {otherRevertibleCookLogs.map((log) => {
                              const timestampLabel = formatDateTime(log.created_at);
                              const noteSnippet = log.adjustments || log.result_note;
                              return (
                                <div key={log.id} className="recipe-detail-note-footer">
                                  <span>
                                    {timestampLabel} · {MEAL_TYPE_LABELS[log.meal_type]} · {log.servings} 人份
                                    {noteSnippet ? ` · ${noteSnippet}` : ''}
                                  </span>
                                  <ActionButton
                                    tone="secondary"
                                    className="recipe-detail-revert-button"
                                    type="button"
                                    aria-label={`撤销 ${timestampLabel} ${MEAL_TYPE_LABELS[log.meal_type]}的做菜记录`}
                                    disabled={Boolean(isRevertingCookLog || revertingCookLogId)}
                                    onClick={() => {
                                      void handleRevertCookLog(log.id);
                                    }}
                                  >
                                    {revertingCookLogId === log.id ? '正在撤销…' : '撤销该次做菜'}
                                  </ActionButton>
                                </div>
                              );
                            })}
                          </div>
                        ) : null}
                      </>
                    ) : (
                      <p>做完一次后，这里会留下本次调整和满意度。</p>
                    )}
                    {revertNotice ? (
                      <div className="recipe-detail-revert-notice" role="status" aria-live="polite">
                        {revertNotice}
                      </div>
                    ) : null}
                    {revertError ? (
                      <div className="recipe-detail-revert-error" role="alert">
                        {revertError}
                      </div>
                    ) : null}
                  </article>
                </div>
              </section>
            </div>

            <aside className="recipe-detail-side-column">
              <section className="recipe-detail-side-card">
                <div className="recipe-detail-section-head">
                  <span><RecipeUiIcon name="basket" /></span>
                  <div>
                    <h3>库存情况</h3>
                    <p>
                      {!isAvailabilityKnown
                        ? `共需 ${selectedIngredientCount} 项食材 · 暂无法判断`
                        : `已有库存 ${selectedReadyCount} / ${selectedIngredientCount} 项`}
                    </p>
                  </div>
                </div>
                <div className={`recipe-detail-stock-summary tone-${selectedCard.availability}`}>
                  <span><RecipeUiIcon name={isAvailabilityReady ? 'check' : 'warning'} /></span>
                  <strong>
                    {!isAvailabilityKnown
                      ? '库存状态暂无法判断'
                      : selectedShortageCount > 0
                        ? '需要先补齐食材'
                        : isAvailabilityReady
                          ? '可以立即开始'
                          : '库存信息待更新'}
                  </strong>
                  <small>
                    {!isAvailabilityKnown
                      ? selectedCard.availabilityDetail || '库存状态待更新'
                      : selectedShortageCount > 0
                        ? `共需 ${selectedIngredientCount} 项食材，还缺少 ${selectedShortageCount} 项`
                        : isAvailabilityReady
                          ? `共需 ${selectedIngredientCount} 项食材，已经备齐`
                          : `共需 ${selectedIngredientCount} 项食材，库存信息待更新`}
                  </small>
                </div>
                {selectedCard.shortages.length > 0 ? (
                  <div className="recipe-detail-shortage-list">
                    <strong>缺少食材</strong>
                    {selectedCard.shortages.slice(0, 3).map((item) => (
                      <span key={`${item.recipeIngredientId ?? item.ingredientName}-${item.unit}`}>
                        · {item.ingredientName} {item.shortageType === 'presence' ? '需补充' : `${item.missingQuantity} ${item.unit}`}
                      </span>
                    ))}
                    {selectedCard.shortages.length > 3 ? (
                      <span className="recipe-detail-shortage-more">等 {selectedCard.shortages.length} 项缺料</span>
                    ) : null}
                  </div>
                ) : isAvailabilityReady ? (
                  <p className="subtle">主要用料已经备齐。</p>
                ) : (
                  <p className="subtle">{selectedCard.availabilityDetail || '库存状态待更新。'}</p>
                )}
                {showShoppingAction && (
                  <button className="recipe-detail-link-button" type="button" onClick={() => onShopping(selectedCard)}>
                    查看采购清单 <RecipeUiIcon name="chevronRight" />
                  </button>
                )}
              </section>

              {SHOW_RECIPE_PLAN_MANAGEMENT && showPlanAction && (
              <section className="recipe-detail-side-card recipe-detail-plan-card">
                <div className="recipe-detail-section-head">
                  <span><RecipeUiIcon name="calendar" /></span>
                  <div>
                    <h3>餐食计划</h3>
                    <p>{selectedRecipePlanItems.length > 0 ? `已加入 ${selectedRecipePlanItems.length} 项餐食计划` : '将此菜谱加入本周餐食计划'}</p>
                  </div>
                </div>
                <ActionButton tone="secondary" size="compact" type="button" onClick={() => onPlan(selectedCard)}>
                  加入餐食计划
                </ActionButton>
              </section>
              )}

              <section className="recipe-detail-side-card">
                <div className="recipe-detail-section-head">
                  <span><RecipeUiIcon name="info" /></span>
                  <div>
                    <h3>菜谱信息</h3>
                  </div>
                </div>
                <dl className="recipe-detail-info-list">
                  <div><dt>最近更新</dt><dd>{formatDateTime(selectedCard.recipe.updated_at)}</dd></div>
                  <div><dt>创建时间</dt><dd>{formatDateTime(selectedCard.recipe.created_at)}</dd></div>
                  <div><dt>创建者</dt><dd>{resolveCreatorLabel(selectedCard.recipe.created_by, members)}</dd></div>
                  <div><dt>来源或备注</dt><dd>{selectedCard.linkedFood ? selectedCard.linkedFood.name : '家庭自制菜谱'}</dd></div>
                </dl>
                {showDeleteAction && (
                  <ActionButton tone="tertiary" size="compact" type="button" onClick={() => void onDelete()} disabled={isDeletingRecipe}>
                    删除菜谱
                  </ActionButton>
                )}
              </section>

            </aside>
          </div>
        </WorkspaceSubpageShell>

  );
}
