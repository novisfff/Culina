import { useState } from 'react';
import type { AiApprovalRequest } from '../../../../api/types';
import { buildUnitPresetOptions } from '../../../ingredients/ingredientWorkspaceForms';
import { StatusBadge } from '../../../ui-kit';
import {
  AiSearchableResourceSelect,
  ApprovalComboboxField,
  ApprovalSelectField,
} from '../../AiApprovalFields';
import type { AiResourceOption, AiResourceOptionLoader } from '../../AiApprovalFields';
import {
  asDraftArray,
  asText,
  draftNumberFromInput,
  draftNumberInputValue,
} from '../../aiDraftValueUtils';
import { AiDraftDisclosureRow } from '../AiDraftDisclosureRow';
import { AiDraftImpactNote } from '../AiDraftImpactNote';
import { AiDraftItemCard } from '../AiDraftItemCard';
import { AiDraftResolvedSummary } from '../AiDraftResolvedSummary';
import { AiDraftSection } from '../AiDraftSection';
import { AiDraftSummaryCard } from '../AiDraftSummaryCard';
import { AiDraftEntityThumb, AiDraftVisualBadge, findResourceOption } from '../AiDraftVisualBadge';
import { normalizeDraftResolvedStatus, resolveDraftStatusCopy } from '../aiDraftStatusModel';

const COMPACT_LIST_THRESHOLD = 3;

const QUANTITY_MODE_OPTIONS = [
  { value: 'track_quantity', label: '记录数量' },
  { value: 'not_track_quantity', label: '只记录是否有库存' },
];

const DONE_OPTIONS = [
  { value: 'false', label: '待买' },
  { value: 'true', label: '已买到' },
];

function recordFrom(value: unknown) {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function actionLabel(action: string) {
  switch (action) {
    case 'create':
      return '新增';
    case 'update':
      return '修改';
    case 'set_done':
      return '更新状态';
    case 'delete':
      return '删除';
    default:
      return action || '待买内容';
  }
}

function doneLabel(value: unknown) {
  return Boolean(value) ? '已买到' : '待买';
}

function quantityMode(value: Record<string, unknown>) {
  const mode = asText(value.quantityMode) || asText(value.quantity_mode);
  return mode === 'not_track_quantity' ? 'not_track_quantity' : 'track_quantity';
}

type ShoppingTargetKind = 'ingredient' | 'food' | 'free_text';

function itemRecord(value: Record<string, unknown>) {
  const mode = quantityMode(value);
  const ingredientId = asText(value.ingredientId) || asText(value.ingredient_id);
  const foodId = asText(value.foodId) || asText(value.food_id);
  const targetType: ShoppingTargetKind = foodId ? 'food' : (ingredientId ? 'ingredient' : 'free_text');
  const title = targetType === 'free_text' && typeof value.title === 'string'
    ? value.title
    : (asText(value.title) || asText(value.ingredientName) || asText(value.ingredient_name) || asText(value.name));
  return {
    ...value,
    title,
    ingredientId,
    foodId,
    targetType,
    quantityMode: mode,
    quantity: draftNumberInputValue(value.quantity, 1),
    unit: asText(value.unit, '份'),
    displayLabel: asText(value.displayLabel) || asText(value.display_label) || '需要补充',
    reason: asText(value.reason),
    done: Boolean(value.done),
  };
}

function operationPreviewRecord(operation: Record<string, unknown>) {
  const action = asText(operation.action);
  if (action === 'create' || action === 'update') {
    return recordFrom(operation.payload);
  }
  return {
    ...recordFrom(operation.before),
    ...recordFrom(operation.payload),
  };
}

function targetTypeLabel(targetType: ShoppingTargetKind) {
  if (targetType === 'food') return '已关联成品';
  if (targetType === 'ingredient') return '已关联食材';
  return '其他采购';
}

function formatQuantity(value: number | '') {
  const numeric = typeof value === 'number' && Number.isFinite(value) ? value : 0;
  return Number.isInteger(numeric) ? String(numeric) : String(Number(numeric.toFixed(1)));
}

function quantitySummary(value: Record<string, unknown>) {
  const item = itemRecord(value);
  if (item.quantityMode === 'not_track_quantity') return item.displayLabel || '需要补充';
  return `${formatQuantity(item.quantity)} ${item.unit}`.trim();
}

function summaryItems(items: Record<string, unknown>[], operations: Record<string, unknown>[]) {
  const records = operations.length > 0
    ? operations.map((operation) => itemRecord(operationPreviewRecord(operation)))
    : items.map(itemRecord);
  const actionCounts = operations.reduce<Record<string, number>>((counts, operation) => {
    const label = actionLabel(asText(operation.action));
    counts[label] = (counts[label] ?? 0) + 1;
    return counts;
  }, {});
  const changeSummary = operations.length > 0
    ? Object.entries(actionCounts).map(([label, count]) => `${label}${count}`).join('、')
    : '新增待买内容';

  const foodCount = records.filter((item) => item.targetType === 'food').length;
  const freeTextCount = records.filter((item) => item.targetType === 'free_text').length;

  return [
    { label: '待买内容', value: `${operations.length > 0 ? operations.length : items.length} 项` },
    { label: '已选择食材', value: `${records.filter((item) => item.targetType === 'ingredient').length} 项` },
    ...(foodCount > 0 ? [{ label: '已选择成品', value: `${foodCount} 项` }] : []),
    ...(freeTextCount > 0 ? [{ label: '其他采购', value: `${freeTextCount} 项` }] : []),
    { label: '只记录是否有库存', value: `${records.filter((item) => item.quantityMode === 'not_track_quantity').length} 项` },
    { label: '状态更新', value: `${operations.filter((item) => asText(item.action) === 'set_done').length} 项` },
    { label: '变更', value: changeSummary },
  ];
}

function resolvedTitle(status: AiApprovalRequest['status'], hasOperations: boolean) {
  if (status === 'pending') return hasOperations ? '待确认采购清单变更' : '待确认采购清单';
  return resolveDraftStatusCopy(status, {
    approved: hasOperations ? '采购清单变更已确认' : '采购清单已确认',
    rejected: '未保存的采购清单草稿',
    expired: '已过期的采购清单草稿',
    cancelled: '已取消的采购清单草稿',
  });
}

function shoppingRecordNeedsAttention(record: ReturnType<typeof itemRecord>): boolean {
  if (!record.title.trim()) return true;
  if (record.quantityMode === 'track_quantity') {
    const qty = typeof record.quantity === 'number' ? record.quantity : Number(record.quantity);
    if (!Number.isFinite(qty) || qty <= 0 || !record.unit.trim()) return true;
  }
  return false;
}

function shoppingEntryNeedsAttention(entry: Record<string, unknown>, isOperation: boolean): boolean {
  if (isOperation) {
    const action = asText(entry.action);
    if (action === 'delete') return true;
    if (action === 'set_done') return false;
    return shoppingRecordNeedsAttention(itemRecord(recordFrom(entry.payload)));
  }
  return shoppingRecordNeedsAttention(itemRecord(entry));
}

export function AiShoppingListDraftView(props: {
  draft: Record<string, unknown>;
  readonly: boolean;
  status: AiApprovalRequest['status'];
  ingredientOptions: readonly AiResourceOption[];
  foodOptions?: readonly AiResourceOption[];
  onDraftChange: (next: Record<string, unknown>) => void;
  onLoadResourceOptions: AiResourceOptionLoader;
}) {
  const operations = asDraftArray(props.draft.operations);
  const items = asDraftArray(props.draft.items);
  const hasOperations = operations.length > 0;
  const activeEntries = hasOperations ? operations : items;
  const useCompactRows = props.status === 'pending' && activeEntries.length > COMPACT_LIST_THRESHOLD;
  const [expandedIndices, setExpandedIndices] = useState<number[]>(() => {
    if (activeEntries.length <= COMPACT_LIST_THRESHOLD) return [];
    const initial: number[] = [];
    activeEntries.forEach((entry, index) => {
      if (shoppingEntryNeedsAttention(entry, hasOperations)) {
        initial.push(index);
      }
    });
    return initial;
  });
  const expandedIndexSet = new Set(expandedIndices);
  const toggleIndexExpanded = (index: number) => {
    setExpandedIndices((current) => (
      current.includes(index) ? current.filter((item) => item !== index) : [...current, index]
    ));
  };
  const allExpanded = useCompactRows && activeEntries.every((_, index) => expandedIndexSet.has(index));
  const toggleAllExpanded = () => {
    if (allExpanded) {
      setExpandedIndices([]);
    } else {
      setExpandedIndices(activeEntries.map((_, index) => index));
    }
  };
  const draftSummaryItems = summaryItems(items, operations);
  const foodOptions = props.foodOptions ?? [];

  const updateDraftItem = (key: string, index: number, patch: Record<string, unknown>) => {
    const currentItems = asDraftArray(props.draft[key]);
    props.onDraftChange({
      ...props.draft,
      [key]: currentItems.map((item, itemIndex) => (
        itemIndex === index ? { ...item, ...patch } : item
      )),
    });
  };

  const addDraftItem = (key: string, item: Record<string, unknown>) => {
    const currentItems = asDraftArray(props.draft[key]);
    const nextIndex = currentItems.length;
    setExpandedIndices((current) => (current.includes(nextIndex) ? current : [...current, nextIndex]));
    props.onDraftChange({ ...props.draft, [key]: [...currentItems, item] });
  };

  const removeDraftItem = (key: string, index: number) => {
    const currentItems = asDraftArray(props.draft[key]);
    if (currentItems.length <= 1) return;
    setExpandedIndices((current) => (
      current
        .filter((itemIndex) => itemIndex !== index)
        .map((itemIndex) => (itemIndex > index ? itemIndex - 1 : itemIndex))
    ));
    props.onDraftChange({
      ...props.draft,
      [key]: currentItems.filter((_, itemIndex) => itemIndex !== index),
    });
  };

  const updateOperationPayloadItem = (index: number, patch: Record<string, unknown>) => {
    props.onDraftChange({
      ...props.draft,
      operations: operations.map((operation, operationIndex) => (
        operationIndex === index
          ? { ...operation, payload: { ...recordFrom(operation.payload), ...patch } }
          : operation
      )),
    });
  };

  const findIngredientOption = (record: Record<string, unknown>) => {
    const item = itemRecord(record);
    if (!item.ingredientId) return null;
    return props.ingredientOptions.find((option) => option.id === item.ingredientId) ?? null;
  };

  const findFoodOption = (record: Record<string, unknown>) => {
    const item = itemRecord(record);
    if (!item.foodId) return null;
    return foodOptions.find((option) => option.id === item.foodId) ?? null;
  };

  const renderShoppingPreviewCard = (item: Record<string, unknown>, index: number, badge: string) => {
    const record = itemRecord(item);
    const previewOption = record.targetType === 'food'
      ? findResourceOption(foodOptions, { id: record.foodId, name: record.title })
      : findResourceOption(props.ingredientOptions, { id: record.ingredientId, name: record.title });
    const previewLeading = record.targetType === 'free_text'
      ? <AiDraftVisualBadge icon="shopping_other" tone="neutral" />
      : <AiDraftEntityThumb imageUrl={previewOption?.imageUrl} category={previewOption?.description} name={record.title} />;
    return (
      <AiDraftItemCard
        key={`${badge}-${record.title}-${index}`}
        title={record.title || '未填写待买名称'}
        summary={quantitySummary(record)}
        leading={previewLeading}
        status={(
          <StatusBadge size="compact" tone={record.targetType === 'free_text' ? 'neutral' : 'plan'}>
            {badge}
          </StatusBadge>
        )}
        className="ai-shopping-list-preview-card"
      >
        <p>{targetTypeLabel(record.targetType)}</p>
        {record.reason ? <p>{record.reason}</p> : null}
      </AiDraftItemCard>
    );
  };

  const renderEditableShoppingItem = (
    item: Record<string, unknown>,
    index: number,
    patchItem: (patch: Record<string, unknown>) => void,
    options: { badge: string; before?: Record<string, unknown>; removable?: boolean; onRemove?: () => void },
  ) => {
    const record = itemRecord(item);
    const selectedIngredient = findIngredientOption(record);
    const selectedFood = findFoodOption(record);
    const isFreeText = record.targetType === 'free_text';
    const isBoundFood = record.targetType === 'food';
    const usesPresenceQuantity = record.quantityMode === 'not_track_quantity';
    const needsAttention = shoppingRecordNeedsAttention(record);
    const unitOptions = buildUnitPresetOptions(selectedIngredient?.unit || selectedFood?.unit || record.unit)
      .map((unit) => ({ value: unit, label: unit }));
    const targetCopy = isFreeText
      ? '直接按名称加入采购清单，不绑定食材库。'
      : isBoundFood
        ? (selectedFood?.description || '已关联成品食物，将按成品库存单位记录。')
        : (selectedIngredient?.description || '已关联食材库。');
    const canUnbind = !isFreeText && !props.readonly;
    const hasFooter = (options.removable && !props.readonly) || canUnbind;
    const itemTitle = record.title || selectedIngredient?.label || selectedFood?.label || '未填写待买名称';
    const itemSummary = quantitySummary(record);
    const badgeLabel = isFreeText ? (hasOperations ? `${options.badge} · 其他采购` : '其他采购') : options.badge;
    const footer = hasFooter ? (
      <>
        {canUnbind ? (
          <button
            className="ghost-button"
            type="button"
            onClick={() => patchItem({
              ingredientId: '',
              ingredient_id: null,
              foodId: '',
              food_id: null,
            })}
          >
            改为其他采购
          </button>
        ) : null}
        {options.removable && !props.readonly ? (
          <button className="ghost-button ai-draft-remove-button" type="button" onClick={options.onRemove}>
            移除待买内容
          </button>
        ) : null}
      </>
    ) : undefined;
    const body = (
      <>
        <p>{targetCopy}</p>
        {options.before ? (
          <AiDraftImpactNote tone="plan" title="原内容与调整后">
            <p>当前：{[asText(options.before.title), quantitySummary(options.before)].filter(Boolean).join(' · ') || '还没有记录'}</p>
            <p>调整后：{[record.title, quantitySummary(record)].filter(Boolean).join(' · ') || '还没有填写'}</p>
          </AiDraftImpactNote>
        ) : null}
        {isFreeText ? (
          <label className="ai-resource-field">
            <span>待买名称</span>
            <input
              className="text-input"
              value={record.title}
              disabled={props.readonly}
              placeholder="例如：保鲜膜、洗洁精"
              onChange={(event) => patchItem({ title: event.target.value })}
            />
          </label>
        ) : null}
        {isBoundFood ? (
          <label className="ai-resource-field">
            <span>采购成品</span>
            <input
              className="text-input"
              value={selectedFood?.label || record.title}
              disabled
              readOnly
            />
          </label>
        ) : (
          <AiSearchableResourceSelect
            kind="ingredient"
            label={isFreeText ? '关联食材（可选）' : '采购食材'}
            value={record.ingredientId}
            selectedLabel={record.ingredientId ? record.title : ''}
            placeholder={isFreeText ? '不选则按其他采购保存' : '选择食材'}
            disabled={props.readonly}
            selectedOption={selectedIngredient}
            loadOptions={props.onLoadResourceOptions}
            onSelect={(option) => {
              const nextMode = option.quantityTrackingMode;
              const modePatch = nextMode === 'not_track_quantity'
                ? {
                    quantityMode: 'not_track_quantity',
                    quantity_mode: 'not_track_quantity',
                    quantity: 1,
                    displayLabel: record.displayLabel || '需要补充',
                    display_label: record.displayLabel || '需要补充',
                  }
                : nextMode === 'track_quantity'
                  ? {
                      quantityMode: 'track_quantity',
                      quantity_mode: 'track_quantity',
                      quantity: typeof record.quantity === 'number' && record.quantity > 0 ? record.quantity : 1,
                      displayLabel: null,
                      display_label: null,
                    }
                  : {};
              patchItem({
                ingredientId: option.id,
                ingredient_id: option.id,
                foodId: '',
                food_id: null,
                title: option.label,
                unit: option.unit || record.unit,
                ...modePatch,
              });
            }}
          />
        )}
        <ApprovalSelectField
          label="数量填写方式"
          value={record.quantityMode}
          disabled={props.readonly || isBoundFood || Boolean(selectedIngredient?.quantityTrackingMode)}
          options={QUANTITY_MODE_OPTIONS}
          onChange={(next) => patchItem({ quantityMode: next, quantity_mode: next })}
        />
        {usesPresenceQuantity ? (
          <label className="ai-resource-field">
            <span>补充内容</span>
            <input
              className="text-input"
              value={record.displayLabel}
              disabled={props.readonly}
              onChange={(event) => patchItem({
                displayLabel: event.target.value,
                display_label: event.target.value,
              })}
            />
          </label>
        ) : (
          <div className="ai-confirmation-grid ai-confirmation-grid-compact">
            <label className="ai-resource-field">
              <span>数量</span>
              <input
                className="text-input"
                type="number"
                min={0.1}
                step={0.1}
                value={draftNumberInputValue(record.quantity, 1)}
                disabled={props.readonly}
                onChange={(event) => patchItem({ quantity: draftNumberFromInput(event.target.value) })}
              />
            </label>
            <ApprovalComboboxField
              label="单位"
              value={record.unit}
              disabled={props.readonly}
              options={unitOptions}
              placeholder="选择或输入单位"
              onChange={(unit) => patchItem({ unit })}
            />
          </div>
        )}
        <label className="ai-resource-field ai-confirmation-copy-field">
          <span>采购原因</span>
          <textarea
            className="text-input"
            rows={2}
            value={record.reason}
            disabled={props.readonly}
            placeholder="为什么需要采购"
            onChange={(event) => patchItem({ reason: event.target.value })}
          />
        </label>
      </>
    );

    const boundOption = isBoundFood
      ? (selectedFood ?? findResourceOption(foodOptions, { id: record.foodId, name: record.title }))
      : (selectedIngredient ?? findResourceOption(props.ingredientOptions, { id: record.ingredientId, name: record.title }));
    const leading = needsAttention
      ? <AiDraftVisualBadge icon="missing" tone="warning" />
      : isFreeText
        ? <AiDraftVisualBadge icon="shopping_other" tone="neutral" />
        : <AiDraftEntityThumb imageUrl={boundOption?.imageUrl} category={boundOption?.description} name={itemTitle} />;

    if (useCompactRows) {
      return (
        <AiDraftDisclosureRow
          key={`${options.badge}-${index}`}
          title={itemTitle}
          summary={[itemSummary, record.reason].filter(Boolean).join(' · ')}
          leading={leading}
          tone={needsAttention ? 'warning' : (isFreeText ? 'neutral' : 'plan')}
          badge={(
            <StatusBadge size="compact" tone={needsAttention ? 'warning' : (isFreeText ? 'neutral' : 'plan')}>
              {needsAttention ? '需补充' : badgeLabel}
            </StatusBadge>
          )}
          expanded={expandedIndexSet.has(index)}
          onToggle={() => toggleIndexExpanded(index)}
          footer={footer}
          className="ai-shopping-list-item-card"
        >
          {body}
        </AiDraftDisclosureRow>
      );
    }

    return (
      <AiDraftItemCard
        key={`${options.badge}-${index}`}
        title={itemTitle}
        summary={itemSummary}
        leading={leading}
        status={(
          <StatusBadge size="compact" tone={isFreeText ? 'neutral' : 'plan'}>
            {badgeLabel}
          </StatusBadge>
        )}
        className="ai-shopping-list-item-card"
        footer={footer}
      >
        {body}
      </AiDraftItemCard>
    );
  };

  if (props.status !== 'pending') {
    const entries = hasOperations ? operations : items;
    return (
      <div className="ai-recipe-editor ai-confirmation-editor ai-shopping-list-draft-editor">
        <AiDraftResolvedSummary
          status={normalizeDraftResolvedStatus(props.status)}
          title={resolvedTitle(props.status, hasOperations)}
          summary={resolveDraftStatusCopy(props.status, {
            approved: hasOperations ? `已按确认执行 ${operations.length} 项采购清单变更` : `已按确认保存 ${items.length} 项采购内容`,
            rejected: hasOperations ? `已拒绝，${operations.length} 项采购清单变更未执行` : `已拒绝，${items.length} 项采购内容未保存`,
            expired: hasOperations ? `已过期，${operations.length} 项采购清单变更未执行` : `已过期，${items.length} 项采购内容未保存`,
            cancelled: hasOperations ? `已取消，${operations.length} 项采购清单变更未执行` : `已取消，${items.length} 项采购内容未保存`,
          })}
          className="ai-shopping-list-summary-card"
        >
          <dl className="ai-draft-summary-items">
            {draftSummaryItems.map((item) => (
              <div key={item.label} className="ai-draft-summary-item">
                <dt>{item.label}</dt>
                <dd>{item.value}</dd>
              </div>
            ))}
          </dl>
        </AiDraftResolvedSummary>
        <AiDraftSection
          title="采购内容预览"
          description="下面展示本次建议的采购内容。"
        >
          {entries.map((entry, index) => (
            hasOperations
              ? renderShoppingPreviewCard(
                  operationPreviewRecord(entry),
                  index,
                  actionLabel(asText(entry.action)),
                )
              : renderShoppingPreviewCard(entry, index, '采购内容')
          ))}
        </AiDraftSection>
      </div>
    );
  }

  const sectionAction = (useCompactRows || (!hasOperations && !props.readonly)) ? (
    <div className="ai-draft-section-actions">
      {useCompactRows ? (
        <button
          className="ghost-button ai-draft-expand-all-button"
          type="button"
          aria-pressed={allExpanded}
          onClick={toggleAllExpanded}
        >
          {allExpanded ? '收起全部' : '展开全部'}
        </button>
      ) : null}
      {!hasOperations && !props.readonly ? (
        <button
          className="ghost-button ai-draft-add-button"
          type="button"
          onClick={() => addDraftItem('items', {
            title: '',
            ingredient_id: null,
            food_id: null,
            quantityMode: 'track_quantity',
            quantity_mode: 'track_quantity',
            quantity: 1,
            unit: '份',
            reason: '',
          })}
        >
          添加待买内容
        </button>
      ) : null}
    </div>
  ) : null;

  return (
    <div className="ai-recipe-editor ai-confirmation-editor ai-shopping-list-draft-editor">
      <AiDraftSummaryCard
        title={resolvedTitle(props.status, hasOperations)}
        items={draftSummaryItems}
        className="ai-shopping-list-summary-card"
      />
      <AiDraftImpactNote tone="plan" title="确认后">
        {hasOperations
          ? '会按下方内容新增、修改、删除或更新采购状态。'
          : '确认后会保存到采购清单；未关联食材的条目会按「其他采购」直接保存。'}
      </AiDraftImpactNote>
      <AiDraftSection
        title={hasOperations ? '采购清单变更' : '采购内容'}
        description={useCompactRows
          ? '条目较多，默认折叠展示摘要，点击任意条目可展开修改。'
          : (hasOperations ? '逐项核对将保存的采购清单变更。' : '核对待买名称、数量与备注；可关联食材库，也可直接作为其他采购保存。')}
        action={sectionAction}
      >
        {hasOperations ? operations.map((operation, index) => {
          const action = asText(operation.action);
          const payload = recordFrom(operation.payload);
          const before = recordFrom(operation.before);
          const beforeRecord = itemRecord(before);

          if (action === 'set_done') {
            const title = beforeRecord.title || asText(operation.targetId) || '待买内容';
            const summary = quantitySummary(beforeRecord);
            const content = (
              <>
                <p>状态：{doneLabel(before.done)} → {doneLabel(payload.done)}</p>
                <ApprovalSelectField
                  label="采购状态"
                  value={String(Boolean(payload.done))}
                  disabled={props.readonly}
                  options={DONE_OPTIONS}
                  onChange={(done) => updateOperationPayloadItem(index, { done: done === 'true' })}
                />
                <label className="ai-resource-field ai-confirmation-copy-field">
                  <span>补充说明</span>
                  <textarea
                    className="text-input"
                    rows={2}
                    value={asText(payload.reason)}
                    disabled={props.readonly}
                    placeholder="可选，补充完成或跳过原因"
                    onChange={(event) => updateOperationPayloadItem(index, { reason: event.target.value })}
                  />
                </label>
              </>
            );
            if (useCompactRows) {
              return (
                <AiDraftDisclosureRow
                  key={`${action}-${asText(operation.targetId)}-${index}`}
                  title={title}
                  summary={`${summary} · ${doneLabel(before.done)} → ${doneLabel(payload.done)}`}
                  tone="plan"
                  badge={<StatusBadge size="compact" tone="plan">{actionLabel(action)}</StatusBadge>}
                  expanded={expandedIndexSet.has(index)}
                  onToggle={() => toggleIndexExpanded(index)}
                  className="ai-shopping-list-item-card"
                >
                  {content}
                </AiDraftDisclosureRow>
              );
            }
            return (
              <AiDraftItemCard
                key={`${action}-${asText(operation.targetId)}-${index}`}
                title={title}
                summary={summary}
                status={actionLabel(action)}
                className="ai-shopping-list-item-card"
              >
                {content}
              </AiDraftItemCard>
            );
          }

          if (action === 'delete') {
            const title = beforeRecord.title || asText(operation.targetId) || '待买内容';
            const summary = quantitySummary(beforeRecord);
            const content = (
              <>
                <p>确认后只删除这份待买内容，不影响食材和库存。</p>
                <AiDraftImpactNote tone="danger" title="删除影响">
                  <p>删除待买内容：{[beforeRecord.title, quantitySummary(beforeRecord), doneLabel(before.done)].filter(Boolean).join(' · ')}</p>
                  <p>不会删除食材，也不会调整库存数量。</p>
                </AiDraftImpactNote>
              </>
            );
            if (useCompactRows) {
              return (
                <AiDraftDisclosureRow
                  key={`${action}-${asText(operation.targetId)}-${index}`}
                  title={title}
                  summary={summary}
                  tone="danger"
                  badge={<StatusBadge size="compact" tone="danger">{actionLabel(action)}</StatusBadge>}
                  expanded={expandedIndexSet.has(index)}
                  onToggle={() => toggleIndexExpanded(index)}
                  className="ai-shopping-list-item-card is-danger"
                >
                  {content}
                </AiDraftDisclosureRow>
              );
            }
            return (
              <AiDraftItemCard
                key={`${action}-${asText(operation.targetId)}-${index}`}
                title={title}
                summary={summary}
                status={actionLabel(action)}
                tone="danger"
                className="ai-shopping-list-item-card is-danger"
              >
                {content}
              </AiDraftItemCard>
            );
          }

          return renderEditableShoppingItem(payload, index, (patch) => updateOperationPayloadItem(index, patch), {
            badge: actionLabel(action),
            before: action === 'update' ? before : undefined,
          });
        }) : items.map((item, index) => renderEditableShoppingItem(item, index, (patch) => updateDraftItem('items', index, patch), {
          badge: '新增',
          removable: items.length > 1,
          onRemove: () => removeDraftItem('items', index),
        }))}
      </AiDraftSection>
    </div>
  );
}
