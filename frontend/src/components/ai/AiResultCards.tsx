import { useEffect, useId, useMemo, useRef, useState } from 'react';
import type {
  AiGeneratedRecipeDraft,
  AiInventoryCardAction,
  AiInventoryResultItem,
  AiProductLoopPrompt,
  AiResultCard,
  AiTodayRecommendationItem,
  AiUiActionsCardData,
  MediaAsset,
} from '../../api/types';
import type { AppNavigationTarget } from '../../app/appNavigationModel';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { MEAL_TYPE_LABELS } from '../../lib/ui';
import {
  AiOperationRevertBoundary,
  useAiOperationRevertWithController,
  type AiOperationRevertController,
} from '../../features/ai-auto-execution/useAiOperationRevert';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { approvalStatusText } from './aiApprovalLabels';
import { AiMealIdeaProposal } from './AiMealIdeaProposal';
import {
  AiDraftEntityPlaceholderIcon,
  AiDraftEntityThumb,
  inferEntityPlaceholderCategory,
  inferEntityPlaceholderKind,
} from './draft-ui/AiDraftVisualBadge';
import {
  evidenceText,
  formatResultTimestamp,
  inventoryExpiryText,
  inventoryItems,
  inventoryStatusText,
  isHighImpactRevert,
  localizeDifficultyLabel,
  localizeInventoryOperationText,
  localizeOperationResultText,
  operationResultEntityLabel,
  operationResultEntityTypeLabel,
  operationResultEntities,
  operationResultOperationLabel,
  operationResultProjection,
  operationResultViewModel,
  recommendationItems,
  recommendationMeta,
  targetForAiEntity,
} from './AiResultCardModel';

export { targetForAiEntity } from './AiResultCardModel';

type NavigateTarget = (target: AppNavigationTarget) => void;

function comparableOperationResultText(value: string) {
  return value.replace(/\s+/g, '').replace(/[，。！？；：,.!?;:]+$/g, '');
}

export function ResultImage({
  asset,
  alt,
  category,
}: {
  asset?: MediaAsset | null;
  alt: string;
  category?: string | null;
}) {
  const imageSrc = resolveMediaUrl(asset, 'thumb');
  const placeholderKind = inferEntityPlaceholderKind(category, alt);
  if (!imageSrc) {
    return (
      <span
        className={`ai-query-card-image ai-query-card-placeholder ai-draft-visual-badge is-placeholder cat-${placeholderKind}`}
        role="img"
        aria-label={alt}
      >
        <AiDraftEntityPlaceholderIcon kind={placeholderKind} size={22} />
      </span>
    );
  }
  return (
    <MediaWithPlaceholder
      className="ai-query-card-image"
      src={imageSrc}
      srcSet={buildMediaSrcSet(asset)}
      sizes={buildMediaSizes('thumb')}
      alt={alt}
      category={inferEntityPlaceholderCategory(category, alt)}
      showLabel={false}
    />
  );
}

const INVENTORY_ACTION_LABELS: Record<AiInventoryCardAction, string> = {
  restock: '补货',
  consume: '扣减库存',
  dispose: '丢弃',
};

function InventoryCard({
  card,
  onInventoryAction,
  isInventoryActionPending,
}: {
  card: AiResultCard;
  onInventoryAction?: (item: AiInventoryResultItem, action: AiInventoryCardAction, card: AiResultCard) => void;
  isInventoryActionPending?: boolean;
}) {
  const items = inventoryItems(card);
  const expiredCount = typeof card.data.expiredCount === 'number' ? card.data.expiredCount : 0;
  return (
    <article className="ai-result-card ai-query-result-card ai-inventory-result-card">
      <header className="ai-query-card-head">
        <div className="ai-query-card-head-main">
          <span className="ai-query-card-eyebrow">家庭库存</span>
          <h3>{card.title}</h3>
        </div>
        <div className="ai-query-card-metrics" aria-label="库存统计">
          <span className="metric-available"><strong>{card.data.availableCount ?? 0}</strong>可用</span>
          <span className="metric-expiring"><strong>{card.data.expiringCount ?? 0}</strong>临期</span>
          <span className="metric-low"><strong>{card.data.lowStockCount ?? 0}</strong>低库存</span>
          {expiredCount > 0 ? (
            <span className="metric-expired"><strong>{expiredCount}</strong>已过期</span>
          ) : null}
        </div>
      </header>
      {items.length > 0 ? (
        <>
          <div className="ai-query-item-grid ai-query-inventory-list">
            {items.slice(0, 6).map((item) => {
              const canShowAction = (item.sourceType === 'ingredient' && Boolean(item.suggestedAction))
                || (item.sourceType === 'food'
                  && Boolean(item.suggestedAction)
                  && (item.suggestedAction === 'restock'
                    ? Boolean(item.foodId)
                    : Boolean(item.inventoryItemId)));
              const isActionDisabled = (() => {
                if (isInventoryActionPending || !onInventoryAction) return true;
                if (item.suggestedAction === 'restock') return false;
                const numericQuantity = Number.parseFloat(String(item.quantity ?? ''));
                return Number.isFinite(numericQuantity) && numericQuantity <= 0;
              })();
              return (
                <section className={`ai-query-item tone-${item.displayStatus}`} key={item.id}>
                  <ResultImage
                    asset={item.image}
                    alt={item.name}
                    category={item.sourceType === 'food' ? '家常菜' : undefined}
                  />
                  <div className="ai-query-item-copy">
                    <div className="ai-query-item-title">
                      <strong>{item.name}</strong>
                      <span className={`ai-query-status tone-${item.displayStatus}`}>
                        {inventoryStatusText(item.displayStatus, item.daysUntilExpiry)}
                      </span>
                    </div>
                    <p>{item.quantity} {item.unit} · {inventoryExpiryText(item)}</p>
                    {item.lastOperation && (
                      <p className={`ai-query-inventory-result tone-${item.lastOperation.action}`}>
                        已{INVENTORY_ACTION_LABELS[item.lastOperation.action]}
                        {item.lastOperation.quantity ? ` ${item.lastOperation.quantity} ${item.lastOperation.unit ?? item.unit}` : ''}
                      </p>
                    )}
                  </div>
                  {canShowAction ? (
                    <div className="ai-query-inventory-actions" aria-label={`${item.name}建议操作`}>
                      <button
                        className={`ghost-button action-${item.suggestedAction}`}
                        type="button"
                        disabled={isActionDisabled}
                        onClick={() => onInventoryAction?.(item, item.suggestedAction!, card)}
                      >
                        {INVENTORY_ACTION_LABELS[item.suggestedAction!]}
                      </button>
                    </div>
                  ) : item.displayStatus === 'available' ? (
                    <span className="ai-query-inventory-idle">无需处理</span>
                  ) : null}
                </section>
              );
            })}
          </div>
          {items.length > 6 ? (
            <p className="ai-query-more-hint">还有 {items.length - 6} 项库存未展开，可前往食材库查看全部。</p>
          ) : null}
        </>
      ) : (
        <div className="ai-query-empty">
          <strong>当前没有可展示的库存</strong>
          <span>库存为空，或没有符合本次查询条件的食材。</span>
        </div>
      )}
    </article>
  );
}

function RecommendationCard({
  card,
  onAddToPlan,
  onNavigate,
}: {
  card: AiResultCard;
  onAddToPlan?: (item: AiTodayRecommendationItem, card: AiResultCard) => void;
  onNavigate?: NavigateTarget;
}) {
  const recommendations = recommendationItems(card);
  const context = card.data.contextSummary;
  return (
    <article className="ai-result-card ai-query-result-card">
      <header className="ai-query-card-head">
        <div className="ai-query-card-head-main">
          <span className="ai-query-card-eyebrow">基于家庭数据</span>
          <h3>{card.title}</h3>
        </div>
        <div className="ai-query-card-context-badges">
          <span className="ai-query-context-badge">
            库存 <strong>{context?.inventoryCount ?? 0}</strong>
          </span>
          <span className="ai-query-context-badge">
            临期 <strong className={context?.expiringCount && context.expiringCount > 0 ? "text-warning" : ""}>{context?.expiringCount ?? 0}</strong>
          </span>
          <span className="ai-query-context-badge">
            菜谱 <strong>{context?.recipeCount ?? 0}</strong>
          </span>
        </div>
      </header>
      {recommendations.length > 0 ? (
        <div className="ai-query-item-grid ai-query-recommendation-list">
          {recommendations.map((item) => {
            const evidence = evidenceText(item);
            const entityTarget = targetForAiEntity({
              type: item.entityType,
              id: item.entityId,
            });
            const planTarget = item.planSelection
              ? targetForAiEntity({ type: 'meal_plan', id: item.planSelection.foodPlanItemId })
              : null;
            return (
              <section className="ai-query-item ai-query-recommendation" key={`${item.entityType}-${item.entityId}`}>
                <ResultImage
                  asset={item.image}
                  alt={item.name}
                  category={item.category ?? (item.entityType === 'recipe' ? '家常菜' : undefined)}
                />
                <div className="ai-query-item-copy">
                  <div className="ai-query-item-title">
                    {entityTarget && onNavigate ? (
                      <button
                        type="button"
                        className="ai-entity-open-button"
                        onClick={() => onNavigate(entityTarget)}
                      >
                        <strong>{item.name}</strong>
                      </button>
                    ) : (
                      <strong>{item.name}</strong>
                    )}
                    <span className="ai-query-kind">{item.entityType === 'recipe' ? '菜谱' : '食物'}</span>
                  </div>
                  {recommendationMeta(item) && <p>{recommendationMeta(item)}</p>}
                  <p className="ai-query-reason">{item.reason}</p>
                  {evidence.length > 0 && (
                    <div className="ai-query-evidence">
                      {evidence.map((value) => <span key={value}>{value}</span>)}
                    </div>
                  )}
                </div>
                <div className="ai-query-item-action">
                  {item.planSelection ? (
                    <button
                      type="button"
                      className="ai-query-plan-added"
                      aria-label="已加入餐食计划"
                      disabled={!planTarget || !onNavigate}
                      onClick={() => {
                        if (planTarget) onNavigate?.(planTarget);
                      }}
                    >
                      <strong>
                        <svg className="added-icon" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round" style={{ marginRight: '4px', display: 'inline-block', verticalAlign: 'middle' }}>
                          <polyline points="20 6 9 17 4 12"></polyline>
                        </svg>
                        已加入餐食计划
                      </strong>
                      <span>{item.planSelection.planDate} · {MEAL_TYPE_LABELS[item.planSelection.mealType]}</span>
                    </button>
                  ) : (
                    <button
                      className="ghost-button ai-recommendation-plan-button"
                      type="button"
                      disabled={!item.foodId || !onAddToPlan}
                      title={item.foodId ? '加入餐食计划' : '需要先选择食物'}
                      onClick={() => onAddToPlan?.(item, card)}
                    >
                      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" style={{ marginRight: '4px', display: 'inline-block', verticalAlign: 'middle' }}>
                        <line x1="12" y1="5" x2="12" y2="19"></line>
                        <line x1="5" y1="12" x2="19" y2="12"></line>
                      </svg>
                      {item.foodId ? '加入餐食计划' : '请先选择食物'}
                    </button>
                  )}
                </div>
              </section>
            );
          })}
        </div>
      ) : (
        <div className="ai-query-empty">
          <strong>暂时没有合适的推荐</strong>
          <span>当前食物或菜谱信息不足，可以先补充家庭食物库。</span>
        </div>
      )}
    </article>
  );
}

function ClarificationCard({
  card,
  onPromptAction,
  isPromptActionPending = false,
}: {
  card: AiResultCard;
  onPromptAction?: (prompt: string) => void;
  isPromptActionPending?: boolean;
}) {
  const question = typeof card.data.question === 'string' ? card.data.question : '请补充必要信息。';
  const missingFields = Array.isArray(card.data.missingFields) ? card.data.missingFields.filter((item): item is string => typeof item === 'string' && item.length > 0) : [];
  const allowFreeText = card.data.allowFreeText !== false;
  const candidates = Array.isArray(card.data.candidates)
    ? card.data.candidates.filter(
      (item): item is { id: string; label: string; summary?: string | null; entityType?: string | null; updatedAt?: string | null; image?: MediaAsset | null } =>
        Boolean(item) && typeof item === 'object' && typeof item.id === 'string' && typeof item.label === 'string',
    )
    : [];
  const isInteractive = Boolean(onPromptAction);
  const [selectedLabel, setSelectedLabel] = useState<string | null>(null);
  const [isManualOpen, setIsManualOpen] = useState(false);
  const [manualText, setManualText] = useState('');
  const [pendingCandidateLabel, setPendingCandidateLabel] = useState<string | null>(null);

  const handleCandidateClick = (label: string) => {
    if (!onPromptAction || isPromptActionPending) return;
    if (isManualOpen && manualText.trim().length > 0) {
      setPendingCandidateLabel(label);
      return;
    }
    setSelectedLabel(label);
    setPendingCandidateLabel(null);
    onPromptAction(label);
  };

  const confirmPendingCandidate = () => {
    if (!pendingCandidateLabel || !onPromptAction) return;
    const chosen = pendingCandidateLabel;
    setManualText('');
    setIsManualOpen(false);
    setPendingCandidateLabel(null);
    setSelectedLabel(chosen);
    onPromptAction(chosen);
  };

  const handleSubmitManual = () => {
    const trimmed = manualText.trim();
    if (!trimmed || !onPromptAction || isPromptActionPending) return;
    setSelectedLabel(trimmed);
    setIsManualOpen(false);
    setManualText('');
    setPendingCandidateLabel(null);
    onPromptAction(trimmed);
  };

  return (
    <article className="ai-result-card ai-query-result-card ai-clarification-card">
      <header className="ai-query-card-head ai-clarification-card-head">
        <div className="ai-clarification-card-head-main">
          <div className="ai-clarification-head-meta">
            <span className="ai-query-card-eyebrow">{isInteractive ? '需要你选一下' : '需要确认'}</span>
            {candidates.length > 0 ? (
              <span className="ai-clarification-count">{candidates.length} 个候选</span>
            ) : missingFields.length > 0 ? (
              <span className="ai-clarification-missing-badge">缺 {missingFields.length} 项信息</span>
            ) : null}
          </div>
          <h3>{card.title}</h3>
        </div>
      </header>
      <p className="ai-query-reason">{question}</p>
      {missingFields.length > 0 && (
        <div className="ai-query-evidence" aria-label="需要补充的信息">
          {missingFields.map((field) => <span key={field}>{field}</span>)}
        </div>
      )}
      {candidates.length > 0 && (
        <div className="ai-clarification-options" aria-label="可选项">
          {candidates.map((item, index) => {
            const detail = [item.summary, item.updatedAt ? `更新于 ${formatResultTimestamp(item.updatedAt)}` : null].filter(Boolean).join(' · ');
            const hasThumb = Boolean(item.image);
            const isSelected = selectedLabel === item.label;
            if (isInteractive) {
              return (
                <button
                  key={item.id}
                  type="button"
                  className={`ai-clarification-option is-interactive${hasThumb ? ' has-thumb' : ''}${isSelected ? ' is-selected' : ''}`}
                  disabled={isPromptActionPending}
                  onClick={() => handleCandidateClick(item.label)}
                >
                  <span className="ai-clarification-option-index">{index + 1}</span>
                  {hasThumb ? (
                    <span className="ai-clarification-option-thumb">
                      <ResultImage asset={item.image} alt={item.label} category={item.entityType === 'recipe' ? '家常菜' : undefined} />
                    </span>
                  ) : null}
                  <span className="ai-clarification-option-copy">
                    <strong>{item.label}</strong>
                    {detail ? <p>{detail}</p> : null}
                  </span>
                  {isSelected ? (
                    <svg className="ai-clarification-option-arrow is-selected" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <polyline points="20 6 9 17 4 12" />
                    </svg>
                  ) : (
                    <svg className="ai-clarification-option-arrow" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M5 12h14m-6-6 6 6-6 6" />
                    </svg>
                  )}
                </button>
              );
            }
            return (
              <section key={item.id} className="ai-clarification-option is-readonly">
                <span className="ai-clarification-option-index">选项 {index + 1}</span>
                <span className="ai-clarification-option-copy">
                  <strong>{item.label}</strong>
                  {detail ? <p>{detail}</p> : null}
                </span>
              </section>
            );
          })}
          {isInteractive && allowFreeText ? (
            <button
              type="button"
              className={`ai-clarification-option ai-clarification-option-manual ai-clarification-manual-trigger${isManualOpen ? ' is-selected' : ''}`}
              disabled={isPromptActionPending}
              onClick={() => {
                setPendingCandidateLabel(null);
                setIsManualOpen((open) => !open);
              }}
            >
              <span className="ai-clarification-manual-copy">自己补充其他做法或要求…</span>
              <span className="ai-clarification-manual-action">{isManualOpen ? '收起输入' : '+ 展开输入'}</span>
            </button>
          ) : null}
        </div>
      )}
      {pendingCandidateLabel ? (
        <div className="ai-human-input-switch-warning ai-clarification-switch-warning" role="alert">
          <div>
            <strong>手动输入还没提交</strong>
            <span>改选会清空刚写的内容，确认改为「{pendingCandidateLabel}」吗？</span>
          </div>
          <div>
            <button className="ghost-button" type="button" onClick={() => setPendingCandidateLabel(null)} disabled={isPromptActionPending}>继续手写</button>
            <button className="solid-button" type="button" onClick={confirmPendingCandidate} disabled={isPromptActionPending}>改选此项</button>
          </div>
        </div>
      ) : null}
      {isInteractive && allowFreeText && isManualOpen ? (
        <div className="ai-clarification-manual-panel">
          <textarea
            className="text-input"
            rows={2}
            value={manualText}
            disabled={isPromptActionPending}
            onChange={(event) => {
              setManualText(event.target.value);
              setPendingCandidateLabel(null);
            }}
            placeholder="例如：用少油清淡版，多加 1 个鸡蛋、不要放葱花…"
          />
          <div className="ai-clarification-manual-actions">
            <button
              type="button"
              className="ghost-button"
              disabled={isPromptActionPending}
              onClick={() => {
                setIsManualOpen(false);
                setPendingCandidateLabel(null);
              }}
            >
              取消
            </button>
            <button
              type="button"
              className="solid-button"
              disabled={isPromptActionPending || manualText.trim().length === 0}
              onClick={handleSubmitManual}
            >
              提交回答
            </button>
          </div>
        </div>
      ) : null}
      <p className="subtle">
        {candidates.length > 0
          ? (isInteractive ? '点击上方任意选项即可直接确认，也可以展开补充其他要求。' : '直接回复选项编号、名称或补充信息即可。')
          : '直接回复你的选择或补充信息即可。'}
      </p>
    </article>
  );
}

function OperationResultCardContent({
  card,
  conversationId,
  onResultCard,
  revertController,
}: {
  card: AiResultCard;
  conversationId?: string;
  onResultCard?: (card: AiResultCard) => void;
  revertController: AiOperationRevertController;
}) {
  const [currentCard, setCurrentCard] = useState(card);
  useEffect(() => setCurrentCard(card), [card]);
  const projection = operationResultProjection(currentCard);
  const serverNow = projection?.server_now ?? '';
  const [clock, setClock] = useState(() => ({
    serverNow,
    offsetMs: projection ? Date.parse(projection.server_now) - Date.now() : Number.NaN,
    clientNowMs: Date.now(),
  }));
  useEffect(() => {
    if (!projection) return undefined;
    const parsedServerNow = Date.parse(projection.server_now);
    const clientNowMs = Date.now();
    setClock({
      serverNow: projection.server_now,
      offsetMs: Number.isFinite(parsedServerNow) ? parsedServerNow - clientNowMs : Number.NaN,
      clientNowMs,
    });
    const updateClock = () => {
      setClock((current) => ({ ...current, clientNowMs: Date.now() }));
    };
    const minuteTimer = window.setInterval(updateClock, 60_000);
    const deadlineMs = projection.revertible_until ? Date.parse(projection.revertible_until) : Number.NaN;
    const effectiveNowMs = clientNowMs + (Number.isFinite(parsedServerNow) ? parsedServerNow - clientNowMs : Number.NaN);
    const remainingMs = deadlineMs - effectiveNowMs;
    const finalMinuteDelayMs = remainingMs >= 60_000 ? remainingMs - 60_000 + 1 : Number.NaN;
    const finalMinuteTimer = Number.isFinite(finalMinuteDelayMs) && finalMinuteDelayMs >= 0
      ? window.setTimeout(updateClock, finalMinuteDelayMs)
      : undefined;
    const deadlineDelayMs = remainingMs + 1;
    const deadlineTimer = Number.isFinite(deadlineDelayMs) && deadlineDelayMs >= 0
      ? window.setTimeout(updateClock, deadlineDelayMs)
      : undefined;
    return () => {
      window.clearInterval(minuteTimer);
      if (finalMinuteTimer !== undefined) window.clearTimeout(finalMinuteTimer);
      if (deadlineTimer !== undefined) window.clearTimeout(deadlineTimer);
    };
  }, [projection?.revertible_until, projection?.server_now]);
  const parsedCurrentServerNow = Date.parse(serverNow);
  const effectiveNowMs = clock.serverNow === serverNow
    ? clock.clientNowMs + clock.offsetMs
    : parsedCurrentServerNow;
  const viewModel = useMemo(
    () => projection ? operationResultViewModel(projection, effectiveNowMs) : null,
    [effectiveNowMs, projection],
  );
  const [isOnline, setIsOnline] = useState(() => navigator.onLine);
  useEffect(() => {
    const updateOnlineState = () => setIsOnline(navigator.onLine);
    window.addEventListener('online', updateOnlineState);
    window.addEventListener('offline', updateOnlineState);
    return () => {
      window.removeEventListener('online', updateOnlineState);
      window.removeEventListener('offline', updateOnlineState);
    };
  }, []);
  const changesetId = typeof currentCard.data.changesetId === 'string' && currentCard.data.changesetId.trim()
    ? currentCard.data.changesetId.trim()
    : typeof currentCard.data.changeset_id === 'string' && currentCard.data.changeset_id.trim()
      ? currentCard.data.changeset_id.trim()
      : null;
  const childOperations = Array.isArray(currentCard.data.childOperations)
    ? currentCard.data.childOperations
    : [];
  const revert = useAiOperationRevertWithController(revertController, {
    operationId: projection?.operation_id ?? undefined,
    changesetId,
    conversationId: conversationId ?? '',
    onResultCard: (nextCard) => {
      setCurrentCard(nextCard);
      onResultCard?.(nextCard);
    },
  });
  const [confirmingRevert, setConfirmingRevert] = useState(false);
  const revertConfirmNoteId = useId();
  const confirmGroupRef = useRef<HTMLDivElement | null>(null);
  const revertTriggerRef = useRef<HTMLButtonElement | null>(null);
  const revertCancelRef = useRef<HTMLButtonElement | null>(null);
  const restoreTriggerFocusRef = useRef(false);
  useEffect(() => {
    if (revert.resultCard) setCurrentCard(revert.resultCard);
  }, [revert.resultCard]);
  const highImpactRevert = projection ? isHighImpactRevert(currentCard, projection) : false;
  const canConfirmRevert = Boolean(
    projection
    && viewModel?.canRevert
    && !revert.isPermanentConflict
    && !revert.isPending
    && isOnline
    && Boolean(conversationId),
  );
  useEffect(() => {
    if (!confirmingRevert) {
      if (restoreTriggerFocusRef.current) {
        restoreTriggerFocusRef.current = false;
        revertTriggerRef.current?.focus();
      }
      return undefined;
    }
    if (!highImpactRevert || !canConfirmRevert) {
      setConfirmingRevert(false);
      return undefined;
    }
    // Move focus safely to the non-destructive "取消" button so keyboard Enter
    // or double-tap on "撤销" never accidentally confirms a high-impact revert.
    revertCancelRef.current?.focus();
    const resetTimer = window.setTimeout(() => {
      if (confirmGroupRef.current?.contains(document.activeElement)) {
        restoreTriggerFocusRef.current = true;
      }
      setConfirmingRevert(false);
    }, 5_000);
    return () => window.clearTimeout(resetTimer);
  }, [confirmingRevert, highImpactRevert, canConfirmRevert, currentCard.id, projection?.operation_id, changesetId]);
  useEffect(() => {
    restoreTriggerFocusRef.current = false;
    setConfirmingRevert(false);
  }, [currentCard.id, projection?.operation_id, changesetId]);
  if (!projection || !viewModel) {
    return (
      <article className="ai-result-card ai-query-result-card ai-operation-result-card">
        <header className="ai-query-card-head">
          <div className="ai-query-card-head-main">
            <span className="ai-query-card-eyebrow">操作结果</span>
            <h3>{localizeInventoryOperationText(currentCard.title)}</h3>
          </div>
        </header>
        <p className="ai-operation-result-status tone-danger">结果详情暂不可用，请刷新后重试。</p>
      </article>
    );
  }
  const entities = operationResultEntities(currentCard);
  const actionSummary = typeof currentCard.data.actionSummary === 'string' ? localizeInventoryOperationText(currentCard.data.actionSummary.trim()) : '';
  const entityCountLabel = typeof currentCard.data.entityCountLabel === 'string' ? localizeInventoryOperationText(currentCard.data.entityCountLabel) : `${entities.length} 项内容`;
  const workspaceLabel = typeof currentCard.data.workspaceLabel === 'string' ? currentCard.data.workspaceLabel : '对应页面';
  const workspaceHint = typeof currentCard.data.workspaceHint === 'string' ? currentCard.data.workspaceHint : `可前往${workspaceLabel}查看`;
  const displayTitle = localizeInventoryOperationText(currentCard.title);
  const normalizedTitle = comparableOperationResultText(displayTitle);
  const normalizedSummary = comparableOperationResultText(actionSummary);
  const shouldShowActionSummary = Boolean(actionSummary) && normalizedSummary !== normalizedTitle;
  const shouldShowEntityCount = entities.length > 0 || (typeof currentCard.data.entityCount === 'number' && currentCard.data.entityCount > 0);
  const destinationText = workspaceHint.trim();
  const showRevert = viewModel.canRevert && !revert.isPermanentConflict;
  const keepAttemptedRevertControl = (revert.hasAttempted || revert.isPermanentConflict) && !showRevert;
  const showRevertControl = showRevert || keepAttemptedRevertControl;
  const terminalRevertControl = keepAttemptedRevertControl;
  const guardedRevertControl = revert.isPending || terminalRevertControl;
  const isAlreadyReverted = projection.result_status === 'reverted' || projection.revert_availability === 'reverted';
  const showPermanentConflictTone = revert.isPermanentConflict && !isAlreadyReverted;
  const revertLabel = revert.isPending
    ? '撤销中…'
    : keepAttemptedRevertControl
      ? isAlreadyReverted ? '已撤销' : '无法撤销'
      : '撤销';
  const displayedStatus = showPermanentConflictTone
    ? (revert.announcement || '无法撤销')
    : (showRevert && !isOnline ? '联网后可重试撤销' : viewModel.statusText);
  const executionExplanation = projection.execution_explanation
    ? localizeInventoryOperationText(projection.execution_explanation)
    : '';
  const normalizedExecutionExplanation = comparableOperationResultText(executionExplanation);
  const normalizedDisplayedStatus = comparableOperationResultText(displayedStatus);
  const shouldShowExecutionExplanation = Boolean(executionExplanation)
    && normalizedExecutionExplanation !== normalizedSummary
    && normalizedExecutionExplanation !== normalizedTitle
    && normalizedExecutionExplanation !== normalizedDisplayedStatus;

  const isCompactReceipt = entities.length <= 1 && childOperations.length === 0;
  return (
    <article className={`ai-result-card ai-query-result-card ai-operation-result-card${isCompactReceipt ? ' is-compact-receipt' : ''}${projection.result_status === 'reverted' ? ' is-reverted' : ''}`}>
      <header className="ai-query-card-head">
        <div className="ai-query-card-head-main">
          <h3>{displayTitle}</h3>
        </div>
        <div className="ai-query-card-context-badges">
          <span className="ai-query-card-eyebrow">{viewModel.eyebrow}</span>
          {shouldShowEntityCount && (
            <span className="ai-query-context-badge">
              涉及 <strong>{entityCountLabel}</strong>
            </span>
          )}
        </div>
      </header>
      {shouldShowActionSummary && <p className="ai-query-reason">{actionSummary}</p>}
      {shouldShowExecutionExplanation && <p className="ai-query-reason">{executionExplanation}</p>}
      {childOperations.length > 0 && (
        <div className="ai-query-evidence" aria-label="组合方案包含的操作">
          {childOperations.map((child) => {
            const rawSummary = child.previewSummary?.trim()
              ? localizeInventoryOperationText(child.previewSummary.trim())
              : '';
            const fallbackLabel = child.draftType === 'meal_plan'
              ? '餐食计划'
              : child.draftType === 'shopping_list'
                ? '待买清单'
                : child.draftType;
            const summaryLabel = rawSummary || fallbackLabel;
            const showCountSuffix = typeof child.entityCount === 'number'
              && (child.entityCount > 1 || (!rawSummary && child.entityCount > 0));
            return (
              <span key={child.operationId || child.draftId}>
                {summaryLabel}
                {showCountSuffix ? ` · ${child.entityCount} 项` : ''}
              </span>
            );
          })}
        </div>
      )}
      {entities.length > 0 && (
        <div className="ai-query-recommendation-list" aria-label="已完成内容">
          {entities.map((item) => {
            const entityLabel = operationResultEntityLabel(item);
            const entityTypeLabel = operationResultEntityTypeLabel(item);
            const operationLabel = operationResultOperationLabel(item);
            const showEntityType = Boolean(entityTypeLabel)
              && entityTypeLabel !== entityLabel
              && entityTypeLabel !== operationLabel;
            const updatedLabel = item.updatedAt ? `更新于 ${formatResultTimestamp(item.updatedAt)}` : null;
            const metaText = [showEntityType ? entityTypeLabel : null, operationLabel || null, updatedLabel]
              .filter(Boolean)
              .join(' · ');
            return (
              <section key={item.id} className="ai-recommendation-item ai-operation-result-item">
                <span className="ai-operation-result-state" aria-label="已完成">
                  <svg viewBox="0 0 20 20" aria-hidden="true">
                    <path d="m5 10 3 3 7-7" />
                  </svg>
                </span>
                <div className="ai-operation-result-item-copy">
                  <strong>{entityLabel}</strong>
                  {metaText ? <p>{metaText}</p> : null}
                </div>
              </section>
            );
          })}
        </div>
      )}
      {showRevertControl ? (
        <div className="ai-operation-result-actions">
          <div className="ai-operation-result-action-group" ref={confirmGroupRef}>
            {confirmingRevert && highImpactRevert && !guardedRevertControl ? (
              <>
                <button
                  key="revert-confirm"
                  className="ghost-button ai-operation-revert-button is-confirming-danger"
                  type="button"
                  aria-describedby={revertConfirmNoteId}
                  disabled={!showRevert || !conversationId || !isOnline}
                  onClick={() => {
                    restoreTriggerFocusRef.current = false;
                    setConfirmingRevert(false);
                    if (projection.operation_id && isOnline) revert.mutate(projection.operation_id);
                  }}
                >
                  确认撤销
                </button>
                <button
                  key="revert-cancel"
                  ref={revertCancelRef}
                  className="ghost-button ai-operation-revert-cancel-button"
                  type="button"
                  onClick={() => {
                    restoreTriggerFocusRef.current = true;
                    setConfirmingRevert(false);
                  }}
                >
                  取消
                </button>
                <div
                  id={revertConfirmNoteId}
                  className="ai-operation-result-revert-note tone-warning"
                  role="status"
                  aria-live="polite"
                >
                  <span>涉及库存或多项变更，确认撤销？</span>
                </div>
              </>
            ) : (
              <>
                <button
                  key="revert-trigger"
                  ref={revertTriggerRef}
                  className="ghost-button ai-operation-revert-button"
                  type="button"
                  disabled={!guardedRevertControl && (!showRevert || !conversationId || !isOnline)}
                  aria-disabled={guardedRevertControl || undefined}
                  aria-busy={revert.isPending}
                  onKeyDown={(event) => {
                    if (guardedRevertControl && (event.key === 'Enter' || event.key === ' ')) event.preventDefault();
                  }}
                  onClick={() => {
                    if (guardedRevertControl) return;
                    if (highImpactRevert) {
                      if (projection.operation_id && isOnline) setConfirmingRevert(true);
                      return;
                    }
                    if (projection.operation_id && isOnline) revert.mutate(projection.operation_id);
                  }}
                >
                  {revertLabel}
                </button>
                <div className={`ai-operation-result-revert-note tone-${showPermanentConflictTone ? 'danger' : viewModel.tone}`}>
                  {displayedStatus ? <span>{displayedStatus}</span> : null}
                  {!showPermanentConflictTone && viewModel.deadlineText ? <strong>{viewModel.deadlineText}</strong> : null}
                </div>
              </>
            )}
          </div>
          {destinationText && (
            <div className="ai-operation-result-footer" aria-label="查看提示">
              <span>查看位置</span>
              <strong>{workspaceLabel}</strong>
              {destinationText !== `可前往${workspaceLabel}查看` && <small>{destinationText}</small>}
            </div>
          )}
        </div>
      ) : (destinationText || displayedStatus) ? (
        <div className="ai-operation-result-meta">
          <div className={`ai-operation-result-revert-note tone-${viewModel.tone}`}>
            {displayedStatus ? <span>{displayedStatus}</span> : null}
            {viewModel.deadlineText ? <strong>{viewModel.deadlineText}</strong> : null}
          </div>
          {destinationText && (
            <div className="ai-operation-result-footer" aria-label="查看提示">
              <span>查看位置</span>
              <strong>{workspaceLabel}</strong>
              {destinationText !== `可前往${workspaceLabel}查看` && <small>{destinationText}</small>}
            </div>
          )}
        </div>
      ) : null}
      <div
        className={`ai-operation-result-announcement ${revert.isError && !isAlreadyReverted ? 'tone-danger' : 'tone-success'}`}
        role="status"
        aria-live="polite"
        aria-atomic="true"
      >
        {revert.isError && isAlreadyReverted ? '操作已撤销' : revert.announcement}
      </div>
    </article>
  );
}

function OperationResultCard(props: {
  card: AiResultCard;
  conversationId?: string;
  onResultCard?: (card: AiResultCard) => void;
}) {
  return (
    <AiOperationRevertBoundary>
      {(revertController) => (
        <OperationResultCardContent {...props} revertController={revertController} />
      )}
    </AiOperationRevertBoundary>
  );
}

function UiActionsCard({ card }: { card: AiResultCard }) {
  const data = card.data as Partial<AiUiActionsCardData>;
  const actions = Array.isArray(data.actions) ? data.actions : [];
  return (
    <article className="ai-result-card ai-query-result-card ai-ui-actions-card">
      <header className="ai-query-card-head">
        <div className="ai-query-card-head-main">
          <span className="ai-query-card-eyebrow">页面助手</span>
          <h3>{card.title}</h3>
        </div>
        <div className="ai-query-card-context-badges">
          <span className="ai-query-context-badge">
            需要处理 <strong>{actions.length}</strong>
          </span>
        </div>
      </header>
      <p className="ai-query-reason">这些事项需要在对应页面完成，请按提示前往处理。</p>
    </article>
  );
}

function RecipeShortageCard({
  card,
  onPromptAction,
  isPromptActionPending,
}: {
  card: AiResultCard;
  onPromptAction?: (prompt: string) => void;
  isPromptActionPending?: boolean;
}) {
  const shortages = Array.isArray(card.data.shortages)
    ? card.data.shortages.filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    : [];
  const actionPrompt = typeof card.data.actionPrompt === 'string'
    ? card.data.actionPrompt
    : '把缺少的食材加入采购清单';
  return (
    <article className="ai-result-card ai-query-result-card ai-recipe-shortage-card">
      <header className="ai-query-card-head">
        <div className="ai-query-card-head-main">
          <span className="ai-query-card-eyebrow">做菜缺少食材</span>
          <h3>{card.title}</h3>
        </div>
        <div className="ai-query-card-context-badges">
          <span className="ai-query-context-badge">缺少 <strong>{shortages.length}</strong> 项</span>
        </div>
      </header>
      <div className="ai-query-recommendation-list ai-recipe-shortage-list" aria-label="缺少的食材">
        {shortages.map((item, index) => {
          const name = typeof item.ingredientName === 'string' ? item.ingredientName : '未命名食材';
          const category = typeof item.category === 'string' ? item.category : null;
          const isPresence = item.shortageType === 'presence';
          const quantity = typeof item.quantity === 'string' || typeof item.quantity === 'number' ? String(item.quantity) : '';
          const unit = typeof item.unit === 'string' ? item.unit : '';
          return (
            <section className="ai-recommendation-item ai-recipe-shortage-item" key={`${String(item.ingredientId ?? name)}-${index}`}>
              <AiDraftEntityThumb name={name} category={category} size="md" />
              <div className="ai-recipe-shortage-item-copy">
                <strong>{name}</strong>
                <p>{isPresence ? '需要补充' : `缺少 ${quantity} ${unit}`}</p>
              </div>
            </section>
          );
        })}
      </div>
      <div className="ai-query-item-action">
        <button
          className="solid-button"
          type="button"
          disabled={!onPromptAction || isPromptActionPending}
          onClick={() => onPromptAction?.(actionPrompt)}
        >
          加入采购清单
        </button>
      </div>
    </article>
  );
}

export function ResultCard({
  card,
  onAddToPlan,
  onInventoryAction,
  isInventoryActionPending,
  onPromptAction,
  isPromptActionPending,
  onProductLoopPrompt,
  onNavigate,
  conversationId,
  onResultCard,
}: {
  card: AiResultCard;
  onAddToPlan?: (item: AiTodayRecommendationItem, card: AiResultCard) => void;
  onInventoryAction?: (item: AiInventoryResultItem, action: AiInventoryCardAction, card: AiResultCard) => void;
  isInventoryActionPending?: boolean;
  onPromptAction?: (prompt: string) => void;
  isPromptActionPending?: boolean;
  onProductLoopPrompt?: (prompt: AiProductLoopPrompt) => void;
  onNavigate?: NavigateTarget;
  conversationId?: string;
  onResultCard?: (card: AiResultCard) => void;
}) {
  if (card.type === 'inventory_summary') {
    return (
      <InventoryCard
        card={card}
        onInventoryAction={onInventoryAction}
        isInventoryActionPending={isInventoryActionPending}
      />
    );
  }
  if (card.type === 'today_recommendation') {
    return <RecommendationCard card={card} onAddToPlan={onAddToPlan} onNavigate={onNavigate} />;
  }
  if ((card.type as string) === 'clarification_request') {
    return (
      <ClarificationCard
        card={card}
        onPromptAction={onPromptAction}
        isPromptActionPending={isPromptActionPending}
      />
    );
  }
  if (card.type === 'operation_result') {
    return (
      <OperationResultCard
        card={card}
        conversationId={conversationId}
        onResultCard={onResultCard}
      />
    );
  }
  if (card.type === 'ui_actions') return <UiActionsCard card={card} />;
  if (card.type === 'recipe_shortage') {
    return (
      <RecipeShortageCard
        card={card}
        onPromptAction={onPromptAction}
        isPromptActionPending={isPromptActionPending}
      />
    );
  }
  if (card.type === 'meal_idea_proposal') {
    return (
      <AiMealIdeaProposal
        card={card}
        onProductLoopPrompt={onProductLoopPrompt}
        disabled={isPromptActionPending}
      />
    );
  }

  if (card.type === 'recipe_draft') {
    const draft = card.data.draft as AiGeneratedRecipeDraft | undefined;
    return (
      <article className="ai-result-card ai-recipe-draft-card">
        <div className="inline-between">
          <h3>{card.title}</h3>
          <span className="subtle">{String(card.data.summary ?? '')}</span>
        </div>
        {draft && (
          <div className="ai-recipe-draft-summary">
            <span>{draft.servings} 人份</span>
            <span>{draft.prep_minutes} 分钟</span>
            <span>{localizeDifficultyLabel(draft.difficulty)}</span>
            <span>{draft.ingredient_items.length} 种食材</span>
            <span>{draft.steps.length} 步</span>
          </div>
        )}
      </article>
    );
  }

  if (card.type === 'approval_request') {
    const statusText = typeof card.data.status === 'string' ? card.data.status : 'pending';
    const instruction = typeof card.data.instruction === 'string' ? card.data.instruction : '等待你确认后再保存。';
    return (
      <article className="ai-result-card ai-approval-card">
        <div className="inline-between">
          <h3>{card.title}</h3>
          <span className={`ai-approval-status status-${statusText}`}>{approvalStatusText(statusText)}</span>
        </div>
        <p>{instruction}</p>
      </article>
    );
  }

  if (card.type === 'meal_plan_draft' || card.type === 'shopping_list_draft' || card.type === 'meal_log_draft' || card.type === 'food_profile_draft') {
    const items = Array.isArray(card.data.items) ? card.data.items : Array.isArray(card.data.foods) ? card.data.foods : [];
    return (
      <article className="ai-result-card">
        <div className="inline-between">
          <h3>{card.title}</h3>
          <span className="subtle">{String(card.data.summary ?? '')}</span>
        </div>
        <div className="ai-recommendation-list">
          {items.slice(0, 6).map((item, index) => {
            const value = item as { title?: string; name?: string; reason?: string; note?: string; date?: string; mealType?: string };
            const localizedMeal = localizeOperationResultText(value.mealType);
            return (
              <section key={`${value.title ?? value.name ?? 'draft'}-${index}`} className="ai-recommendation-item">
                <strong>{value.title ?? value.name ?? '待确认内容'}</strong>
                <p>{value.reason ?? value.note ?? [value.date, localizedMeal].filter(Boolean).join(' · ')}</p>
              </section>
            );
          })}
        </div>
        {items.length > 6 ? (
          <p className="ai-query-more-hint">还有 {items.length - 6} 项内容未展开。</p>
        ) : null}
      </article>
    );
  }

  return (
    <article className="ai-result-card ai-error-card">
      <h3>{card.title}</h3>
      <p>{String(card.data.message ?? '请稍后重试。')}</p>
    </article>
  );
}
