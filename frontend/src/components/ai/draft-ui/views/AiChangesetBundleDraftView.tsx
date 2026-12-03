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
import { AiDraftItemCard } from '../AiDraftItemCard';
import { AiDraftResolvedSummary } from '../AiDraftResolvedSummary';
import { AiDraftSection } from '../AiDraftSection';
import { AiDraftSummaryCard } from '../AiDraftSummaryCard';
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

export function AiChangesetBundleDraftView(props: AiChangesetBundleDraftViewProps) {
  const { bundle, readonly, status, commitConflict } = props;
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
    props.onBundleChange(toggleBundleItemSelectionWithDependencies(bundle, draftId, selected));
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

  return (
    <div className="ai-changeset-bundle-view">
      <AiDraftSummaryCard
        title={bundle.bundleKind === 'generic_ref_dag' ? '跨模块联动方案概览' : '组合方案单概览'}
        tone={summaryTone}
        items={[
          { label: '勾选执行', value: `${selectedCount} / ${bundle.items.length} 组` },
          {
            label: '提交方式',
            value: bundle.bundleKind === 'generic_ref_dag' ? '单事务按依赖序提交' : '单事务整包提交',
          },
          {
            label: '校验状态',
            value: warningOrErrorCount > 0 ? `${warningOrErrorCount} 组需留意` : '全部校验通过',
          },
        ]}
      >
        {bundle.summary ? <p className="ai-changeset-bundle-summary">{bundle.summary}</p> : null}
      </AiDraftSummaryCard>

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
        description="你可以勾选要执行的分组，也可以在每组内直接微调数量、日期或理由；确认后会一次性原子写入。"
      >
        <div className="ai-changeset-item-list">
          {bundle.items.map((item) => {
            const itemConflicts = conflictsByDraftId.get(item.draftId) ?? [];
            const hasConflict = itemConflicts.length > 0;
            const statusMeta = dryRunStatusMeta(item.dryRunStatus, hasConflict);
            const typeLabel = draftTypeDisplayLabel(item.draftType);
            const itemTone = !item.selected
              ? 'neutral'
              : hasConflict || item.dryRunStatus === 'error'
                ? 'danger'
                : item.dryRunStatus === 'warning'
                  ? 'warning'
                  : 'plan';

            const effectiveDepends = effectiveItemDependsOnRefs(item);
            return (
              <AiDraftItemCard
                key={item.draftId}
                className={`ai-changeset-item-card${item.selected ? '' : ' is-deselected'}${hasConflict ? ' has-conflict' : ''}`}
                title={`${item.seq}. ${typeLabel}`}
                summary={item.previewSummary || undefined}
                tone={itemTone}
                status={(
                  <div className="ai-changeset-item-controls">
                    <StatusBadge tone={item.selected ? statusMeta.tone : 'neutral'} size="compact">
                      {item.selected ? statusMeta.label : '不执行'}
                    </StatusBadge>
                    <label className="ai-changeset-item-toggle">
                      <input
                        type="checkbox"
                        checked={item.selected}
                        disabled={readonly}
                        aria-label={`勾选执行 ${typeLabel}`}
                        onChange={(event) => toggleItemSelected(item.draftId, event.target.checked)}
                      />
                      <span>{item.selected ? '执行' : '跳过'}</span>
                    </label>
                  </div>
                )}
              >
                {(item.tempRefKey || effectiveDepends.length > 0) ? (
                  <div className="ai-changeset-item-refs" aria-label="依赖关系">
                    {item.tempRefKey ? (
                      <StatusBadge tone="plan" size="compact">
                        {`产出 #${item.tempRefKey}`}
                      </StatusBadge>
                    ) : null}
                    {effectiveDepends.map((refKey) => (
                      <StatusBadge key={refKey} tone="neutral" size="compact">
                        {`依赖 #${refKey}`}
                      </StatusBadge>
                    ))}
                  </div>
                ) : null}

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

                {item.selected ? (
                  <div className="ai-changeset-item-editor">
                    {renderChildDraftEditor(item, props, (nextPayload) => updateItemPayload(item.draftId, nextPayload))}
                  </div>
                ) : (
                  <p className="ai-changeset-item-skipped-note">已取消勾选，本次确认不会执行此项。</p>
                )}
              </AiDraftItemCard>
            );
          })}
        </div>
      </AiDraftSection>
    </div>
  );
}
