import { useEffect, useId, useRef, useState } from 'react';
import type {
  AiChangesetBundle,
  AiChangesetBundleItem,
  AiChangesetCommitConflict,
  AiChangesetCommitConflictItem,
  Ingredient,
} from '../../../../api/types';
import { StatusBadge } from '../../../ui-kit';
import type { AiResourceOption, AiResourceOptionLoader } from '../../AiApprovalFields';
import { AiInventoryIntakeApproval } from '../../AiInventoryIntakeApproval';
import { AiInventoryOperationEditor } from '../../AiInventoryOperationEditor';
import { inventoryOperationDraftFromRecord } from '../../aiInventoryOperationDraftModel';
import { asDraftArray, asText } from '../../aiDraftValueUtils';
import { AiDraftImpactNote } from '../AiDraftImpactNote';
import { AiDraftResolvedSummary } from '../AiDraftResolvedSummary';
import { AiDraftSection } from '../AiDraftSection';
import { AiDraftDomainIcon, draftTypeToIconKind } from '../AiDraftVisualBadge';
import { normalizeDraftResolvedStatus, resolveDraftStatusCopy } from '../aiDraftStatusModel';
import { AiFoodProfileDraftView } from './AiFoodProfileDraftView';
import { AiGeneratedRecipeDraftView } from './AiGeneratedRecipeDraftView';
import { AiIngredientProfileDraftView } from './AiIngredientProfileDraftView';
import { AiMealLogDraftView } from './AiMealLogDraftView';
import { AiMealPlanDraftView } from './AiMealPlanDraftView';
import { AiRecipeOperationDraftView } from './AiRecipeOperationDraftView';
import { AiShoppingListDraftView } from './AiShoppingListDraftView';
import { recipeDraftFromRecord } from './aiRecipeDraftViewModel';
import {
  canApplyLatestConflictState,
  draftTypeDisplayLabel,
  dryRunStatusMeta,
  effectiveItemDependsOnRefs,
  toggleBundleItemSelectionWithDependencies,
  updateBundleItemPayload,
} from './changesetApprovalModel';

export type AiChangesetBundleDraftViewProps = {
  bundle: AiChangesetBundle;
  readonly: boolean;
  status: string;
  commitConflict?: AiChangesetCommitConflict | null;
  foodOptions: readonly AiResourceOption[];
  foodCategoryOptions: Array<{ value: string; label: string; description?: string }>;
  ingredientOptions: readonly AiResourceOption[];
  ingredients: readonly Ingredient[];
  onBundleChange: (next: AiChangesetBundle) => void;
  onDeselectConflicts?: () => void;
  onApplyLatestConflictState?: () => void;
  onLoadResourceOptions: AiResourceOptionLoader;
};

function resolvedChangesetSummary(status: string, selectedCount: number, totalCount: number) {
  return resolveDraftStatusCopy(status, {
    approved: `已按确认执行 ${selectedCount} / ${totalCount} 组变更`,
    rejected: `已拒绝，未执行任何变更（原方案共 ${totalCount} 组）`,
    expired: `该组合方案已过期，未执行任何变更（原方案共 ${totalCount} 组）`,
    cancelled: `该组合方案已取消，未执行任何变更（原方案共 ${totalCount} 组）`,
  });
}

function renderChildDraftEditor(
  item: AiChangesetBundleItem,
  props: AiChangesetBundleDraftViewProps,
  onPayloadChange: (nextPayload: Record<string, unknown>) => void,
) {
  switch (item.draftType) {
    case 'meal_plan':
      return (
        <AiMealPlanDraftView
          draft={item.payload}
          readonly={props.readonly}
          status={props.status}
          foodOptions={props.foodOptions}
          ingredientOptions={props.ingredientOptions}
          onDraftChange={onPayloadChange}
          onLoadResourceOptions={props.onLoadResourceOptions}
        />
      );
    case 'shopping_list':
      return (
        <AiShoppingListDraftView
          draft={item.payload}
          readonly={props.readonly}
          status={props.status}
          ingredientOptions={props.ingredientOptions}
          foodOptions={props.foodOptions}
          onDraftChange={onPayloadChange}
          onLoadResourceOptions={props.onLoadResourceOptions}
        />
      );
    case 'meal_log':
      return (
        <AiMealLogDraftView
          draft={item.payload}
          readonly={props.readonly}
          status={props.status}
          foodOptions={props.foodOptions}
          onDraftChange={onPayloadChange}
          onLoadResourceOptions={props.onLoadResourceOptions}
        />
      );
    case 'food_profile':
      return (
        <AiFoodProfileDraftView
          draft={item.payload}
          readonly={props.readonly}
          status={props.status}
          categoryOptions={props.foodCategoryOptions}
          ingredients={props.ingredients}
          ingredientOptions={props.ingredientOptions}
          onLoadResourceOptions={props.onLoadResourceOptions}
          onDraftChange={onPayloadChange}
        />
      );
    case 'ingredient_profile':
      return (
        <AiIngredientProfileDraftView
          draft={item.payload}
          readonly={props.readonly}
          status={props.status}
          onDraftChange={onPayloadChange}
        />
      );
    case 'recipe': {
      const action = asText(item.payload.action);
      const isFlatRecipeDraft = !action && asText(item.payload.schemaVersion) !== 'recipe_operation.v1';
      if (isFlatRecipeDraft) {
        const flatRecipe = recipeDraftFromRecord(item.payload);
        return (
          <AiGeneratedRecipeDraftView
            recipe={flatRecipe}
            readonly={props.readonly}
            status={props.status}
            ingredients={props.ingredients}
            ingredientOptions={props.ingredientOptions}
            onRecipeChange={(next) => {
              onPayloadChange({
                ...item.payload,
                title: next.title,
                servings: next.servings,
                prep_minutes: next.prep_minutes,
                difficulty: next.difficulty,
                ingredient_items: next.ingredient_items,
                steps: next.steps,
                tips: next.tips,
                scene_tags: next.scene_tags,
                media_ids: next.media_ids,
              });
            }}
            onLoadResourceOptions={props.onLoadResourceOptions}
          />
        );
      }
      return (
        <AiRecipeOperationDraftView
          draft={item.payload}
          readonly={props.readonly}
          status={props.status}
          ingredients={props.ingredients}
          ingredientOptions={props.ingredientOptions}
          onDraftChange={onPayloadChange}
          onLoadResourceOptions={props.onLoadResourceOptions}
        />
      );
    }
    case 'inventory_intake':
      return (
        <AiInventoryIntakeApproval
          draft={item.payload}
          readonly={props.readonly}
          status={props.status}
          foodOptions={props.foodOptions}
          ingredientOptions={props.ingredientOptions}
          onChange={onPayloadChange}
        />
      );
    case 'inventory_operation': {
      const draft = inventoryOperationDraftFromRecord(item.payload);
      return (
        <AiInventoryOperationEditor
          draft={draft}
          readonly={props.readonly}
          status={props.status}
          foodOptions={props.foodOptions}
          ingredientOptions={props.ingredientOptions}
          onUpdateItem={(index, patch) => {
            const operations = asDraftArray(item.payload.operations);
            onPayloadChange({
              ...item.payload,
              operations: operations.map((entry, entryIndex) => (
                entryIndex === index ? { ...entry, ...patch } : entry
              )),
            });
          }}
          onRemoveItem={(index) => {
            const operations = asDraftArray(item.payload.operations);
            if (operations.length <= 1) return;
            onPayloadChange({
              ...item.payload,
              operations: operations.filter((_, entryIndex) => entryIndex !== index),
            });
          }}
        />
      );
    }
    default:
      return (
        <p className="subtle">
          {item.previewSummary || `${draftTypeDisplayLabel(item.draftType)}内容已准备就绪。`}
        </p>
      );
  }
}

function extractRefDisplayLabel(item: AiChangesetBundleItem): string {
  const payload = item.payload;
  const nestedPayload = (
    payload.payload && typeof payload.payload === 'object' && !Array.isArray(payload.payload)
      ? payload.payload as Record<string, unknown>
      : null
  );
  const directName = (
    asText(payload.name)
    || asText(payload.title)
    || asText(nestedPayload?.name)
    || asText(nestedPayload?.title)
  ).trim();
  if (directName) return directName;

  const summary = asText(item.previewSummary).trim();
  if (summary) {
    const strippedParens = summary.replace(/[（(][^）)]*[）)]/g, '').trim();
    const parts = strippedParens.split('·').map((part) => part.trim()).filter(Boolean);
    if (parts.length >= 2 && /^(创建|新增|修改|更新|删除)/.test(parts[0])) {
      return parts[1];
    }
    if (parts.length > 0) return parts[0];
  }
  return draftTypeDisplayLabel(item.draftType);
}

function splitChangesetItemSummary(item: AiChangesetBundleItem, typeLabel: string): {
  headline: string;
  detail: string;
} {
  const raw = asText(item.previewSummary).trim();
  if (!raw) {
    return { headline: typeLabel, detail: '' };
  }
  const parenMatch = raw.match(/^(.*?)\s*[（(]([^）)]+)[）)]\s*$/);
  if (parenMatch) {
    const base = parenMatch[1].trim();
    const detail = parenMatch[2].trim();
    if (base) {
      return { headline: base, detail };
    }
  }
  const segments = raw.split(' · ').map((part) => part.trim()).filter(Boolean);
  if (segments.length >= 3) {
    return {
      headline: segments[0],
      detail: segments.slice(1).join(' · '),
    };
  }
  return { headline: raw, detail: '' };
}

function shouldAutoExpandItem(
  item: AiChangesetBundleItem,
  hasConflict: boolean,
  totalItems: number,
): boolean {
  if (!item.selected) return false;
  if (totalItems <= 1) return true;
  return (
    hasConflict
    || item.dryRunStatus === 'error'
    || item.dryRunStatus === 'warning'
    || (item.diagnostics?.length ?? 0) > 0
  );
}

function buildInitialExpandedDraftIds(
  bundle: AiChangesetBundle,
  commitConflict?: AiChangesetCommitConflict | null,
): Record<string, boolean> {
  const initial: Record<string, boolean> = {};
  const conflictSet = new Set((commitConflict?.conflicts ?? []).map((entry) => entry.draftId));
  for (const item of bundle.items) {
    if (shouldAutoExpandItem(item, conflictSet.has(item.draftId), bundle.items.length)) {
      initial[item.draftId] = true;
    }
  }
  return initial;
}

export function AiChangesetBundleDraftView(props: AiChangesetBundleDraftViewProps) {
  const { bundle, readonly, status, commitConflict } = props;
  const idPrefix = useId();
  const [expandedDraftIds, setExpandedDraftIds] = useState<Record<string, boolean>>(() => (
    buildInitialExpandedDraftIds(bundle, commitConflict)
  ));
  const previousChangesetIdRef = useRef(bundle.changesetId);

  useEffect(() => {
    if (previousChangesetIdRef.current === bundle.changesetId) return;
    previousChangesetIdRef.current = bundle.changesetId;
    setExpandedDraftIds(buildInitialExpandedDraftIds(bundle, commitConflict));
  }, [bundle, commitConflict]);

  useEffect(() => {
    const conflicts = commitConflict?.conflicts ?? [];
    if (conflicts.length === 0) return;
    setExpandedDraftIds((current) => {
      let changed = false;
      const next = { ...current };
      for (const entry of conflicts) {
        if (!next[entry.draftId]) {
          next[entry.draftId] = true;
          changed = true;
        }
      }
      return changed ? next : current;
    });
  }, [commitConflict]);

  const conflictsByDraftId = new Map<string, AiChangesetCommitConflictItem[]>();
  for (const entry of commitConflict?.conflicts ?? []) {
    const existing = conflictsByDraftId.get(entry.draftId) ?? [];
    existing.push(entry);
    conflictsByDraftId.set(entry.draftId, existing);
  }

  const selectedCount = bundle.items.filter((item) => item.selected).length;
  const warningOrErrorCount = bundle.items.filter((item) => (
    conflictsByDraftId.has(item.draftId)
    || item.dryRunStatus === 'warning'
    || item.dryRunStatus === 'error'
  )).length;

  if (readonly && status !== 'pending') {
    const resolvedStatus = normalizeDraftResolvedStatus(status);
    const isApproved = resolvedStatus === 'approved';
    return (
      <div className="ai-changeset-bundle-view">
        <AiDraftResolvedSummary
          status={resolvedStatus}
          title={resolveDraftStatusCopy(status, {
            approved: '组合方案单已执行',
            rejected: '未执行的组合方案单',
            expired: '已过期的组合方案单',
            cancelled: '已取消的组合方案单',
          })}
          summary={resolvedChangesetSummary(status, selectedCount, bundle.items.length)}
        >
          <ul className="ai-changeset-resolved-list">
            {bundle.items.map((item) => (
              <li key={item.draftId} className="ai-changeset-resolved-item">
                <strong>{`${item.seq}. ${draftTypeDisplayLabel(item.draftType)}`}</strong>
                <span>{item.previewSummary || '组合方案条目'}</span>
                <StatusBadge
                  tone={isApproved && item.selected ? 'success' : 'neutral'}
                  size="compact"
                >
                  {item.selected ? (isApproved ? '已执行' : '未执行') : '已跳过'}
                </StatusBadge>
              </li>
            ))}
          </ul>
        </AiDraftResolvedSummary>
      </div>
    );
  }

  const toggleItemSelected = (draftId: string, selected: boolean) => {
    if (readonly) return;
    if (!selected) {
      setExpandedDraftIds((current) => {
        if (!current[draftId]) return current;
        const next = { ...current };
        delete next[draftId];
        return next;
      });
    }
    props.onBundleChange(toggleBundleItemSelectionWithDependencies(bundle, draftId, selected));
  };

  const toggleItemExpanded = (draftId: string) => {
    setExpandedDraftIds((current) => ({
      ...current,
      [draftId]: !current[draftId],
    }));
  };

  const selectableItems = bundle.items.filter((item) => item.selected);
  const allExpanded = selectableItems.length > 0
    && selectableItems.every((item) => Boolean(expandedDraftIds[item.draftId]));
  const toggleAllExpanded = () => {
    if (allExpanded) {
      setExpandedDraftIds({});
      return;
    }
    const next: Record<string, boolean> = {};
    for (const item of selectableItems) {
      next[item.draftId] = true;
    }
    setExpandedDraftIds(next);
  };

  const updateItemPayload = (draftId: string, nextPayload: Record<string, unknown>) => {
    if (readonly) return;
    props.onBundleChange(updateBundleItemPayload(bundle, draftId, nextPayload));
  };

  const canRefreshLatest = canApplyLatestConflictState(commitConflict ?? null);
  const summaryTone = commitConflict || bundle.items.some((item) => item.dryRunStatus === 'error')
    ? 'danger'
    : warningOrErrorCount > 0
      ? 'warning'
      : 'plan';

  const refProducerByKey = new Map<string, { seq: number; label: string }>();
  for (const item of bundle.items) {
    if (item.tempRefKey) {
      refProducerByKey.set(item.tempRefKey, {
        seq: item.seq,
        label: extractRefDisplayLabel(item),
      });
    }
  }

  return (
    <div className="ai-changeset-bundle-view">
      <div
        className={`ai-changeset-compact-strip tone-${summaryTone}`}
        aria-label={bundle.bundleKind === 'generic_ref_dag' ? '跨模块联动方案概览' : '组合方案单概览'}
      >
        <div className="ai-changeset-compact-strip-main">
          <strong className="ai-changeset-compact-strip-title">
            {bundle.bundleKind === 'generic_ref_dag' ? '跨模块联动方案概览' : '组合方案单概览'}
          </strong>
          <span className="ai-changeset-compact-strip-meta">
            已选 <b>{selectedCount}</b> / {bundle.items.length} 组 · {bundle.bundleKind === 'generic_ref_dag' ? '按依赖顺序一并保存' : '整包一并保存'}
          </span>
        </div>
        <StatusBadge
          tone={summaryTone === 'danger' ? 'danger' : summaryTone === 'warning' ? 'warning' : 'success'}
          size="compact"
        >
          {warningOrErrorCount > 0 ? `${warningOrErrorCount} 组需留意` : '全部就绪'}
        </StatusBadge>
        {bundle.summary ? <p className="ai-changeset-bundle-summary">{bundle.summary}</p> : null}
      </div>

      {commitConflict ? (
        <AiDraftImpactNote tone="danger" title="检测到内容变化，未写入任何数据">
          <div className="ai-changeset-conflict-panel">
            <p className="ai-changeset-conflict-message">{commitConflict.message}</p>
            <p className="ai-changeset-conflict-preserve-note">
              你刚才的勾选与编辑已完整保留，可取消勾选冲突项或应用最新状态后直接重新提交。
            </p>
            {commitConflict.conflicts.length > 0 ? (
              <ul className="ai-changeset-conflict-list">
                {commitConflict.conflicts.map((entry, index) => (
                  <li key={`${entry.draftId}-${entry.targetId ?? entry.code}-${index}`} className="ai-changeset-conflict-item">
                    <strong>{`${draftTypeDisplayLabel(entry.draftType)}：${entry.message}`}</strong>
                    {entry.currentValue?.label || entry.currentValue?.summary ? (
                      <p className="ai-changeset-conflict-current">
                        最新状态：{[entry.currentValue.label, entry.currentValue.summary].filter(Boolean).join(' · ')}
                      </p>
                    ) : null}
                    {entry.recoveryHint ? (
                      <p className="ai-changeset-conflict-hint">{entry.recoveryHint}</p>
                    ) : null}
                  </li>
                ))}
              </ul>
            ) : null}
            {!readonly ? (
              <div className="ai-changeset-conflict-actions">
                {props.onDeselectConflicts ? (
                  <button
                    type="button"
                    className="ghost-button ai-changeset-recovery-button"
                    onClick={props.onDeselectConflicts}
                  >
                    取消勾选冲突项
                  </button>
                ) : null}
                {props.onApplyLatestConflictState && canRefreshLatest ? (
                  <button
                    type="button"
                    className="ghost-button ai-changeset-recovery-button"
                    onClick={props.onApplyLatestConflictState}
                  >
                    应用最新状态
                  </button>
                ) : null}
              </div>
            ) : null}
          </div>
        </AiDraftImpactNote>
      ) : null}

      <AiDraftSection
        title="包含变更分组"
        description={bundle.items.length > 1
          ? '点击任意步骤可展开核对或微调，确认后将按顺序一并保存。'
          : '你可以勾选要保存的内容，也可以直接微调数量、日期或备注。'}
        action={bundle.items.length > 1 ? (
          <button
            type="button"
            className="ghost-button ai-draft-expand-all-button"
            disabled={selectableItems.length === 0}
            aria-pressed={allExpanded}
            onClick={toggleAllExpanded}
          >
            {allExpanded ? '收起全部' : '展开全部'}
          </button>
        ) : null}
      >
        <div className="ai-changeset-item-list">
          {bundle.items.map((item) => {
            const itemConflicts = conflictsByDraftId.get(item.draftId) ?? [];
            const hasConflict = itemConflicts.length > 0;
            const statusMeta = dryRunStatusMeta(item.dryRunStatus, hasConflict);
            const typeLabel = draftTypeDisplayLabel(item.draftType);
            const isExpanded = item.selected && Boolean(expandedDraftIds[item.draftId]);
            const panelId = `${idPrefix}-${item.draftId}`;
            const itemTone = !item.selected
              ? 'neutral'
              : hasConflict || item.dryRunStatus === 'error'
                ? 'danger'
                : item.dryRunStatus === 'warning'
                  ? 'warning'
                  : 'plan';

            const effectiveDepends = effectiveItemDependsOnRefs(item);
            const resolvedDeps = effectiveDepends.map((refKey) => {
              const producer = refProducerByKey.get(refKey);
              return producer ? `${producer.seq}. ${producer.label}` : `#${refKey}`;
            });
            const { headline, detail } = splitChangesetItemSummary(item, typeLabel);
            const hasDiagnostics = itemConflicts.length > 0 || (item.diagnostics ?? []).length > 0;
            const hasSubRow = Boolean(detail || resolvedDeps.length > 0 || !item.selected);
            const isReadyStatus = item.selected && !hasConflict && item.dryRunStatus !== 'warning' && item.dryRunStatus !== 'error';

            return (
              <article
                key={item.draftId}
                className={[
                  'ai-draft-item-card',
                  `tone-${itemTone}`,
                  'ai-changeset-item-card',
                  item.selected ? '' : 'is-deselected',
                  hasConflict ? 'has-conflict' : '',
                  isExpanded ? 'is-expanded' : 'is-collapsed',
                ].filter(Boolean).join(' ')}
              >
                <div className="ai-changeset-item-header">
                  <label className="ai-changeset-item-toggle" title={item.selected ? '取消勾选将跳过此步' : '勾选以执行此步'}>
                    <span className="ai-changeset-checkbox">
                      <input
                        className="ai-changeset-checkbox-input"
                        type="checkbox"
                        checked={item.selected}
                        disabled={readonly}
                        aria-label={`勾选执行 ${typeLabel}`}
                        onChange={(event) => toggleItemSelected(item.draftId, event.target.checked)}
                      />
                      <span className="ai-changeset-checkbox-box" aria-hidden="true">
                        <svg
                          viewBox="0 0 16 16"
                          width="12"
                          height="12"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth="2.15"
                          strokeLinecap="round"
                          strokeLinejoin="round"
                        >
                          <path d="M3.4 8.3 6.5 11.4 12.6 4.9" />
                        </svg>
                      </span>
                    </span>
                  </label>
                  <button
                    type="button"
                    className="ai-changeset-item-disclosure"
                    aria-expanded={isExpanded}
                    aria-controls={item.selected ? panelId : undefined}
                    aria-label={`${isExpanded ? '收起' : '展开'} ${item.seq}. ${typeLabel}`}
                    disabled={!item.selected}
                    onClick={() => toggleItemExpanded(item.draftId)}
                  >
                    <span className={`ai-changeset-step-index${item.selected ? '' : ' is-muted'}`} aria-hidden="true">
                      {item.seq}
                    </span>
                    <span className="ai-changeset-item-copy">
                      <span className="ai-changeset-item-title-row">
                        <span className="ai-changeset-domain-tag">
                          <AiDraftDomainIcon kind={draftTypeToIconKind(item.draftType)} size={12} />
                          <span>{typeLabel}</span>
                        </span>
                        <strong className="ai-changeset-item-title">{headline}</strong>
                      </span>
                      {hasSubRow ? (
                        <span className="ai-changeset-item-subrow">
                          {detail ? <span className="ai-changeset-item-detail">{detail}</span> : null}
                          {resolvedDeps.length > 0 ? (
                            <span className="ai-changeset-item-deps" aria-label="依赖关系">
                              <svg
                                viewBox="0 0 16 16"
                                width="12"
                                height="12"
                                fill="none"
                                stroke="currentColor"
                                strokeWidth="1.6"
                                strokeLinecap="round"
                                strokeLinejoin="round"
                                aria-hidden="true"
                              >
                                <polyline points="9 11 13 7 9 3" />
                                <path d="M3 13V9a2 2 0 0 1 2-2h8" />
                              </svg>
                              <span>{`依赖 ${resolvedDeps.join('、')}`}</span>
                            </span>
                          ) : null}
                          {!item.selected ? (
                            <span className="ai-changeset-item-skipped-note">已跳过，本次不会执行</span>
                          ) : null}
                        </span>
                      ) : null}
                    </span>
                    <span className="ai-changeset-item-controls">
                      {isReadyStatus ? (
                        <span className="ai-changeset-status-ready">
                          <svg
                            viewBox="0 0 16 16"
                            width="13"
                            height="13"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="2"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            aria-hidden="true"
                          >
                            <polyline points="3.5 8.5 6.5 11.5 12.5 4.5" />
                          </svg>
                          <span>{statusMeta.label}</span>
                        </span>
                      ) : (
                        <StatusBadge tone={item.selected ? statusMeta.tone : 'neutral'} size="compact">
                          {item.selected ? statusMeta.label : '不执行'}
                        </StatusBadge>
                      )}
                      {item.selected ? (
                        <svg
                          className={`ai-changeset-item-chevron${isExpanded ? ' is-expanded' : ''}`}
                          viewBox="0 0 24 24"
                          width="15"
                          height="15"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth="2"
                          strokeLinecap="round"
                          strokeLinejoin="round"
                          aria-hidden="true"
                        >
                          <polyline points="6 9 12 15 18 9" />
                        </svg>
                      ) : null}
                    </span>
                  </button>
                </div>

                {hasDiagnostics ? (
                  <div className="ai-changeset-item-meta-strip">
                    {itemConflicts.length > 0 ? (
                      <div className="ai-changeset-item-diagnostics tone-danger" role="alert">
                        {itemConflicts.map((conflict, idx) => (
                          <div key={`${conflict.code}-${idx}`} className="ai-changeset-diagnostic-row">
                            <strong>{conflict.message}</strong>
                            {conflict.currentValue?.summary ? (
                              <span>{`当前状态：${asText(conflict.currentValue.label)} ${conflict.currentValue.summary}`.trim()}</span>
                            ) : null}
                            {conflict.recoveryHint ? <span>{conflict.recoveryHint}</span> : null}
                          </div>
                        ))}
                      </div>
                    ) : null}

                    {(item.diagnostics ?? []).length > 0 ? (
                      <div className="ai-changeset-item-diagnostics tone-warning">
                        {(item.diagnostics ?? []).map((diag, idx) => (
                          <div key={`${diag.code}-${idx}`} className="ai-changeset-diagnostic-row">
                            <strong>{diag.message}</strong>
                            {diag.recoveryHint ? <span>{diag.recoveryHint}</span> : null}
                          </div>
                        ))}
                      </div>
                    ) : null}
                  </div>
                ) : null}

                {isExpanded ? (
                  <div id={panelId} className="ai-changeset-item-editor">
                    <div className="ai-changeset-guided-editor">
                      <div className="ai-changeset-guided-editor-bar">
                        <span>{`正在微调第 ${item.seq} 步 · ${typeLabel}`}</span>
                        <button
                          type="button"
                          className="ai-changeset-guided-collapse-btn"
                          onClick={() => toggleItemExpanded(item.draftId)}
                        >
                          收起
                        </button>
                      </div>
                      {renderChildDraftEditor(item, props, (nextPayload) => updateItemPayload(item.draftId, nextPayload))}
                    </div>
                  </div>
                ) : null}
              </article>
            );
          })}
        </div>
      </AiDraftSection>
    </div>
  );
}
