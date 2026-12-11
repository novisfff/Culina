import { useId, useState } from 'react';
import type { AiInventoryBatchOption, InventoryStatus } from '../../../api/types';
import { resolveMediaUrl } from '../../../lib/assets';
import { INVENTORY_STORAGE_PRESETS, buildUnitPresetOptions } from '../../../components/ingredients/ingredientWorkspaceForms';
import { ApprovalComboboxField, ApprovalSelectField, type AiResourceOption } from './AiApprovalFields';
import {
  inventoryOperationItemDisplayName,
  type InventoryOperationDraftItemPatch,
  type InventoryOperationDraftItemViewModel,
  type InventoryOperationDraftViewModel,
} from './aiInventoryOperationDraftModel';
import { draftNumberFromInput, draftNumberInputValue } from './aiDraftValueUtils';
import { AiDraftDisclosureRow } from '../draft-ui/AiDraftDisclosureRow';
import { AiDraftImpactNote } from '../draft-ui/AiDraftImpactNote';
import { AiDraftItemCard } from '../draft-ui/AiDraftItemCard';
import { AiDraftResolvedSummary } from '../draft-ui/AiDraftResolvedSummary';
import { AiDraftSection } from '../draft-ui/AiDraftSection';
import { AiDraftSummaryCard } from '../draft-ui/AiDraftSummaryCard';
import { AiDraftEntityThumb, findResourceOption } from '../draft-ui/AiDraftVisualBadge';
import { normalizeDraftResolvedStatus, resolveDraftStatusCopy } from '../draft-ui/aiDraftStatusModel';

const COMPACT_LIST_THRESHOLD = 3;

const ACTION_LABELS: Record<string, string> = {
  consume: '扣减库存',
  dispose: '丢弃',
};

const INVENTORY_STATUS_OPTIONS = [
  { value: 'fresh', label: '新鲜' },
  { value: 'opened', label: '已开封' },
  { value: 'frozen', label: '冷冻' },
  { value: 'expiring', label: '临期' },
];

function formatInventoryQuantity(quantity: unknown, unit: string | null | undefined) {
  const numeric = typeof quantity === 'number' && Number.isFinite(quantity) ? quantity : 0;
  const display = Number.isInteger(numeric) ? String(numeric) : String(Number(numeric.toFixed(2)));
  const unitText = unit ?? '';
  return `${display}${unitText ? ` ${unitText}` : ''}`;
}

function resolveCurrentRemainingQuantity(
  item: InventoryOperationDraftItemViewModel,
  batchOptions: AiInventoryBatchOption[],
  inventoryItemId: string,
): number | null {
  const normalizedUnit = item.unit.trim();
  if (inventoryItemId) {
    const selectedBatch = batchOptions.find((option) => option.id === inventoryItemId);
    if (selectedBatch) {
      return !normalizedUnit || selectedBatch.unit.trim() === normalizedUnit
        ? selectedBatch.remainingQuantity
        : null;
    }
  }
  if (batchOptions.length > 0) {
    if (normalizedUnit && batchOptions.every((option) => option.unit.trim() === normalizedUnit)) {
      return Number(batchOptions.reduce((sum, option) => sum + option.remainingQuantity, 0).toFixed(4));
    }
    return null;
  }
  if (typeof item.remainingQuantity === 'number' && Number.isFinite(item.remainingQuantity)) {
    const baselineUnit = item.defaultUnit?.trim();
    if (baselineUnit && normalizedUnit && baselineUnit !== normalizedUnit) {
      return null;
    }
    return item.remainingQuantity;
  }
  return null;
}

function inventorySummaryItems(operations: InventoryOperationDraftItemViewModel[]) {
  const counts = operations.reduce<Record<string, number>>((acc, item) => {
    const action = item.action || 'consume';
    acc[action] = (acc[action] ?? 0) + 1;
    return acc;
  }, {});
  const hasFood = operations.some((item) => item.targetType === 'food');
  const hasIngredient = operations.some((item) => item.targetType !== 'food');
  const targetKeys = new Set(
    operations
      .map((item) =>
        item.targetType === 'food'
          ? `food:${item.foodId || item.foodName || ''}`
          : `ingredient:${item.ingredientId || item.ingredientName || ''}`,
      )
      .filter((key) => !key.endsWith(':')),
  );
  const targetLabel = hasFood && !hasIngredient ? '涉及成品' : hasFood && hasIngredient ? '涉及库存项' : '涉及食材';
  return [
    { label: '扣减库存', value: `${counts.consume ?? 0} 项` },
    { label: '丢弃', value: `${counts.dispose ?? 0} 项` },
    { label: targetLabel, value: `${targetKeys.size} 种` },
  ];
}

function unitOptionsForItem(item: InventoryOperationDraftItemViewModel) {
  const preferred = item.defaultUnit || item.unit;
  return buildUnitPresetOptions(preferred).map((unit) => ({ value: unit, label: unit }));
}

function storageOptionsForItem(item: InventoryOperationDraftItemViewModel) {
  const values = [
    ...item.storageLocationOptions,
    ...item.ingredientStorageLocations,
    item.defaultStorage ?? '',
    item.storageLocation ?? '',
    ...INVENTORY_STORAGE_PRESETS,
  ].map((value) => value.trim()).filter(Boolean);
  return Array.from(new Set(values)).map((value) => ({ value, label: value }));
}

function batchLabel(batchOptions: AiInventoryBatchOption[], inventoryItemId: string) {
  if (!inventoryItemId) return '按到期日自动选择';
  return batchOptions.find((option) => option.id === inventoryItemId)?.label ?? '当前所选库存';
}

function operationDescription(
  action: string,
  item: InventoryOperationDraftItemViewModel,
  batchOptions: AiInventoryBatchOption[],
  inventoryItemId: string,
) {
  if (action === 'dispose') {
    return [
      batchLabel(batchOptions, inventoryItemId),
      `剩余 ${formatInventoryQuantity(item.remainingQuantity, item.unit)}`,
    ].join(' · ');
  }
  return inventoryItemId
    ? `已指定库存：${batchLabel(batchOptions, inventoryItemId)}`
    : '按到期日优先扣减';
}

export function AiInventoryOperationEditor({
  draft,
  readonly,
  status,
  foodOptions,
  ingredientOptions,
  onUpdateItem,
  onRemoveItem,
}: {
  draft: InventoryOperationDraftViewModel;
  readonly: boolean;
  status?: string;
  foodOptions?: readonly AiResourceOption[];
  ingredientOptions?: readonly AiResourceOption[];
  onUpdateItem: (index: number, patch: InventoryOperationDraftItemPatch) => void;
  onRemoveItem: (index: number) => void;
}) {
  const operations = draft.operations;
  const fieldIdPrefix = useId();
  const [expandedDetails, setExpandedDetails] = useState<Record<string, boolean>>({});
  const useCompactRows = !readonly && operations.length > COMPACT_LIST_THRESHOLD;
  const [expandedOpIndices, setExpandedOpIndices] = useState<number[]>(() => {
    if (operations.length <= COMPACT_LIST_THRESHOLD) return [];
    const initial: number[] = [];
    operations.forEach((item, index) => {
      const action = item.action || 'consume';
      const qty = typeof item.quantity === 'number' ? item.quantity : Number(item.quantity);
      if (action === 'dispose' || !Number.isFinite(qty) || qty <= 0) {
        initial.push(index);
      }
    });
    return initial;
  });
  const expandedOpSet = new Set(expandedOpIndices);
  const toggleOpExpanded = (index: number) => {
    setExpandedOpIndices((current) => (
      current.includes(index) ? current.filter((i) => i !== index) : [...current, index]
    ));
  };
  const allOpsExpanded = useCompactRows && operations.every((_, index) => expandedOpSet.has(index));
  const toggleAllOpsExpanded = () => {
    setExpandedOpIndices(allOpsExpanded ? [] : operations.map((_, index) => index));
  };
  const handleRemoveItem = (index: number) => {
    setExpandedOpIndices((current) => (
      current.filter((i) => i !== index).map((i) => (i > index ? i - 1 : i))
    ));
    onRemoveItem(index);
  };
  const toggleDetails = (key: string) => {
    setExpandedDetails((current) => ({ ...current, [key]: !current[key] }));
  };
  const summaryItems = inventorySummaryItems(operations);
  const isResolved = Boolean(status && status !== 'pending');

  if (readonly) {
    const resolved = normalizeDraftResolvedStatus(status);
    const isApproved = resolved === 'approved';
    const resultCards = (
      <div className="ai-inventory-operation-result-list">
        <div className="ai-inventory-operation-result-copy">
          <h4>{isResolved ? (isApproved ? '变更结果' : '原计划变更内容') : '待确认变更内容'}</h4>
          <p>
            {isResolved
              ? (isApproved ? '每项变更的数量、库存和备注' : '原建议的变更数量、库存和备注（未执行）')
              : '请先处理上一条待确认内容，再核对以下库存变更'}
          </p>
        </div>
        {operations.map((item, index) => {
          const action = item.action || 'consume';
          const targetId = item.targetType === 'food' ? (item.foodId ?? '') : (item.ingredientId ?? '');
          const inventoryItemId = item.inventoryItemId ?? '';
          const batchOptions = item.batchOptions;
          return (
            <AiDraftItemCard
              key={`${action}-${inventoryItemId || targetId}-${index}`}
              title={inventoryOperationItemDisplayName(item)}
              summary={operationDescription(action, item, batchOptions, inventoryItemId)}
              status={`${ACTION_LABELS[action] ?? '处理'} · ${formatInventoryQuantity(item.quantity, item.unit)}`}
              tone={action === 'dispose' ? 'danger' : 'warning'}
              className={`ai-inventory-operation-resolved-item action-${action}`}
            >
              {action === 'dispose' && item.reason ? <p>丢弃原因：{item.reason}</p> : null}
            </AiDraftItemCard>
          );
        })}
      </div>
    );

    return (
      <div className="ai-recipe-editor ai-confirmation-editor ai-inventory-operation-editor">
        {isResolved ? (
          <AiDraftResolvedSummary
            status={resolved}
            title={resolveDraftStatusCopy(status, {
              approved: '库存变更结果',
              rejected: '库存变更未执行',
              expired: '库存变更建议已过期',
              cancelled: '库存变更建议已取消',
            })}
            summary={resolveDraftStatusCopy(status, {
              approved: '已按确认内容完成变更；这里保留结果供你核对。',
              rejected: '本次库存变更已拒绝，家庭库存未被修改。',
              expired: '本次库存变更建议已过期，家庭库存未被修改。',
              cancelled: '本次库存变更建议已取消，家庭库存未被修改。',
            })}
            className="ai-inventory-operation-resolved-summary"
          >
            <dl className="ai-draft-summary-items">
              {summaryItems.map((item) => (
                <div key={item.label} className="ai-draft-summary-item">
                  <dt>{item.label}</dt>
                  <dd>{item.value}</dd>
                </div>
              ))}
            </dl>
            {resultCards}
          </AiDraftResolvedSummary>
        ) : (
          <>
            <AiDraftSummaryCard
              title="库存变更内容"
              items={summaryItems}
              tone="neutral"
              className="ai-inventory-operation-summary-card"
            />
            {resultCards}
          </>
        )}
      </div>
    );
  }

  return (
    <div className="ai-recipe-editor ai-confirmation-editor ai-inventory-operation-editor">
      <AiDraftSummaryCard
        title="待确认库存变更"
        items={summaryItems}
        className="ai-inventory-operation-summary-card"
      />
      <AiDraftImpactNote tone="plan" title="确认后将" className="ai-inventory-operation-submit-summary">
        <p>{operations.length} 项库存变更会正式修改家庭库存。</p>
      </AiDraftImpactNote>

      <AiDraftSection
        title="变更内容"
        description={
          useCompactRows
            ? '条目较多，默认折叠展示摘要，丢弃项自动展开，点击任意条目可展开修改。'
            : operations.every((item) => item.targetType === 'food')
              ? '核对成品食物、变更方式和库存信息。'
              : operations.some((item) => item.targetType === 'food')
                ? '核对食材或成品、变更方式和库存信息。'
                : '核对食材、变更方式和库存信息。'
        }
        action={useCompactRows ? (
          <button
            type="button"
            className="ghost-button ai-draft-expand-all-button"
            aria-pressed={allOpsExpanded}
            onClick={toggleAllOpsExpanded}
          >
            {allOpsExpanded ? '收起全部' : '展开全部'}
          </button>
        ) : null}
        className="ai-inventory-operation-items-section"
      >
        <div className="ai-inventory-operation-list">
          {operations.map((item, index) => {
            const action = item.action || 'consume';
            const targetId = item.targetType === 'food' ? (item.foodId ?? '') : (item.ingredientId ?? '');
            const inventoryItemId = item.inventoryItemId ?? '';
            const detailKey = `${action}-${item.targetType}-${targetId || 'unknown'}-${index}`;
            const batchOptions = item.batchOptions;
            const canUseAutomaticBatch = item.expectedInventoryItemRowVersion == null;
            const image = item.image;
            const conversionNote = item.conversionNote ?? '';
            const sourceQuantity = item.sourceQuantity;
            const sourceUnit = item.sourceUnit ?? '';
            const quantityInputId = `${fieldIdPrefix}-quantity-${index}`;
            const conversionSummary = conversionNote || (
              sourceQuantity !== null && sourceUnit
                ? `来自 ${sourceQuantity} ${sourceUnit}`
                : ''
            );
            const itemTitle = inventoryOperationItemDisplayName(item);
            const itemDesc = operationDescription(action, item, batchOptions, inventoryItemId);
            const actionBadge = <span className={`ai-inventory-operation-kind action-${action}`}>{ACTION_LABELS[action] ?? '处理'}</span>;
            const footer = operations.length > 1 ? (
              <button
                className="ghost-button ai-draft-remove-button compact-remove"
                type="button"
                onClick={() => handleRemoveItem(index)}
              >
                移除
              </button>
            ) : undefined;
            const hasConsumeBatchSelector = action === 'consume' && batchOptions.length > 0;
            const currentRemainingQty = resolveCurrentRemainingQuantity(item, batchOptions, inventoryItemId);
            const numericDelta = typeof item.quantity === 'number' && Number.isFinite(item.quantity) && item.quantity > 0
              ? item.quantity
              : null;
            const expectedRemainingPreview = currentRemainingQty !== null && numericDelta !== null
              ? `当前 ${formatInventoryQuantity(currentRemainingQty, item.unit)} → 预计剩余 ${formatInventoryQuantity(Math.max(0, Number((currentRemainingQty - numericDelta).toFixed(4))), item.unit)}`
              : '';
            const body = (
              <>
                <div className={hasConsumeBatchSelector ? 'ai-inventory-operation-consume-row' : undefined}>
                  <div className="ai-inventory-operation-qty-shell">
                    <div className="ai-inventory-quantity-group">
                      <label className="ai-inventory-quantity-label" htmlFor={quantityInputId}>
                        {action === 'dispose' ? '丢弃数量' : '扣减数量'}
                      </label>
                      <div className="ai-inventory-quantity-controls">
                        <input
                          id={quantityInputId}
                          className="text-input quantity-input"
                          type="number"
                          min={0.01}
                          step={0.01}
                          value={draftNumberInputValue(item.quantity, 0.01)}
                          onChange={(event) => onUpdateItem(index, {
                            quantity: draftNumberFromInput(event.target.value),
                          })}
                        />
                        <ApprovalComboboxField
                          label="单位"
                          value={item.unit}
                          disabled={readonly}
                          placeholder="单位"
                          options={unitOptionsForItem(item)}
                          className="ai-inventory-unit-field"
                          onChange={(value) => onUpdateItem(index, { unit: value })}
                        />
                      </div>
                      {expectedRemainingPreview ? (
                        <small className="ai-inventory-operation-subtext">{expectedRemainingPreview}</small>
                      ) : null}
                      {action === 'consume' && !inventoryItemId ? (
                        <small className="ai-inventory-operation-subtext">默认优先扣减更早到期的库存</small>
                      ) : null}
                      {conversionSummary ? <small className="ai-inventory-conversion-note">{conversionSummary}</small> : null}
                    </div>
                  </div>

                  {hasConsumeBatchSelector ? (
                    <div className="ai-inventory-operation-details">
                      <div className="ai-inventory-progressive-section">
                        <div className="ai-inventory-operation-detail-copy">
                          <strong>选择库存</strong>
                          <span>
                            {inventoryItemId
                              ? '已指定库存，只会扣减这份库存。'
                              : '按到期日优先：确认时会优先扣减更早到期的库存。'}
                          </span>
                        </div>
                        <button
                          className="tertiary-button ai-inventory-detail-toggle"
                          type="button"
                          aria-expanded={Boolean(expandedDetails[detailKey])}
                          onClick={() => toggleDetails(detailKey)}
                        >
                          {expandedDetails[detailKey] ? '收起库存选择' : '指定库存'}
                        </button>
                        {expandedDetails[detailKey] ? (
                          <ApprovalSelectField
                            label="库存"
                            value={inventoryItemId}
                            disabled={readonly}
                            options={[
                              ...(canUseAutomaticBatch ? [{ value: '', label: '自动优先扣减临期库存' }] : []),
                              ...batchOptions.map((option) => ({
                                value: option.id,
                                label: `${option.label} · 剩余 ${option.remainingQuantity} ${option.unit}`,
                              })),
                            ]}
                            onChange={(value) => onUpdateItem(index, { inventoryItemId: value || null })}
                          />
                        ) : null}
                      </div>
                    </div>
                  ) : null}
                </div>

                {action === 'dispose' ? (
                  <AiDraftImpactNote
                    tone="danger"
                    title="丢弃影响"
                    className="ai-inventory-operation-dispose-impact"
                  >
                    <div className="ai-inventory-dispose-block">
                      <p className="ai-inventory-dispose-alert-text">
                        确认后会丢弃 <strong>{batchLabel(batchOptions, inventoryItemId)}</strong> 中的库存（当前剩余 {formatInventoryQuantity(item.remainingQuantity, item.unit)}）。
                      </p>
                      <label className="ai-resource-field ai-inventory-dispose-reason">
                        <span>丢弃原因 <small className="is-required">*</small></span>
                        <textarea
                          className="text-input compact-reason-textarea"
                          rows={1}
                          required
                          value={item.reason}
                          placeholder="请填写丢弃原因（例如：已过期、变质）"
                          onChange={(event) => onUpdateItem(index, { reason: event.target.value })}
                        />
                      </label>
                    </div>
                  </AiDraftImpactNote>
                ) : null}
              </>
            );

            const matchedOption = findResourceOption(
              item.targetType === 'food' ? foodOptions : ingredientOptions,
              { id: targetId, name: itemTitle },
            );
            const resolvedPhotoUrl = (image ? resolveMediaUrl(image, 'thumb') : undefined)
              ?? matchedOption?.imageUrl;
            const itemLeading = (
              <AiDraftEntityThumb
                imageUrl={resolvedPhotoUrl}
                category={matchedOption?.description}
                name={itemTitle}
                tone={action === 'dispose' ? 'danger' : 'warning'}
              />
            );

            if (useCompactRows) {
              return (
                <AiDraftDisclosureRow
                  key={detailKey}
                  title={itemTitle}
                  summary={`${formatInventoryQuantity(item.quantity, item.unit)} · ${itemDesc}`}
                  leading={itemLeading}
                  tone={action === 'dispose' ? 'danger' : 'warning'}
                  badge={actionBadge}
                  expanded={expandedOpSet.has(index)}
                  onToggle={() => toggleOpExpanded(index)}
                  footer={footer}
                  className={`ai-inventory-operation-item action-${action}`}
                >
                  {body}
                </AiDraftDisclosureRow>
              );
            }

            return (
              <AiDraftItemCard
                key={detailKey}
                title={itemTitle}
                summary={itemDesc}
                leading={itemLeading}
                status={actionBadge}
                tone={action === 'dispose' ? 'danger' : 'warning'}
                className={`ai-inventory-operation-item action-${action}`}
                footer={footer}
              >
                {body}
              </AiDraftItemCard>
            );
          })}
        </div>
      </AiDraftSection>
    </div>
  );
}
