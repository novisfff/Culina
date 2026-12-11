import { useState } from 'react';
import type { AiApprovalRequest } from '../../../../api/types';
import { todayKey } from '../../../../lib/date';
import { DatePickerField, StatusBadge } from '../../../../components/ui-kit';
import {
  AiSearchableResourceSelect,
  ApprovalSelectField,
  IngredientQuantityPicker,
  normalizeMealPlanIngredientItems,
  ResourceSelectIcon,
} from '../../approvals/AiApprovalFields';
import type { AiResourceOption, AiResourceOptionLoader } from '../../approvals/AiApprovalFields';
import { asDraftArray, asText } from '../../approvals/aiDraftValueUtils';
import { AiDraftDisclosureRow } from '../AiDraftDisclosureRow';
import { AiDraftImpactNote } from '../AiDraftImpactNote';
import { AiDraftItemCard } from '../AiDraftItemCard';
import { AiDraftResolvedSummary } from '../AiDraftResolvedSummary';
import { AiDraftSection } from '../AiDraftSection';
import { AiDraftSummaryCard } from '../AiDraftSummaryCard';
import { AiDraftEntityThumb, AiDraftVisualBadge, findResourceOption } from '../AiDraftVisualBadge';
import { normalizeDraftResolvedStatus, resolveDraftStatusCopy } from '../aiDraftStatusModel';
import { AI_MEAL_TYPE_OPTIONS, aiMealTypeLabel } from '../mealTypeOptions';
import { isRefToken, resolveRefProducerLabel, type RefProducerSummary } from './changesetApprovalModel';

const COMPACT_LIST_THRESHOLD = 3;

const PLAN_STATUS_OPTIONS = [
  { value: 'planned', label: '计划中' },
  { value: 'skipped', label: '已跳过' },
];

type MissingIngredient = { ingredientId: string; name: string; quantity: number | ''; unit: string };

function recordFrom(value: unknown) {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

const mealTypeLabel = aiMealTypeLabel;

function mealPlanActionLabel(action: string) {
  switch (action) {
    case 'create': return '新增';
    case 'update': return '修改';
    case 'set_status': return '更新状态';
    case 'delete': return '删除';
    default: return action || '计划';
  }
}

function mealPlanStatusLabel(value: unknown) {
  switch (asText(value, 'planned')) {
    case 'planned': return '计划中';
    case 'cooked': return '已完成';
    case 'skipped': return '已跳过';
    default: return asText(value) || '计划中';
  }
}

function mealPlanItemRecord(value: Record<string, unknown>) {
  return {
    ...value,
    date: asText(value.date),
    mealType: asText(value.mealType, 'dinner'),
    title: asText(value.title) || asText(value.foodName) || asText(value.name),
    foodId: asText(value.foodId) || asText(value.food_id),
    reason: asText(value.reason),
  };
}

function mealPlanMissingIngredientCount(value: Record<string, unknown>) {
  const detailedItems = asDraftArray(value.missingIngredientItems ?? value.missing_ingredient_items);
  if (detailedItems.length > 0) return detailedItems.length;
  const simpleItems = value.missingIngredients ?? value.missing_ingredients;
  return Array.isArray(simpleItems) ? simpleItems.length : 0;
}

function isPureCreateOperations(operations: Record<string, unknown>[]) {
  return operations.length > 0 && operations.every((operation) => asText(operation.action) === 'create');
}

function mealPlanSummaryItems(operations: Record<string, unknown>[]) {
  const planItems = operations.map((operation) => mealPlanItemRecord({ ...recordFrom(operation.before), ...recordFrom(operation.payload) }));
  const dates = new Set(planItems.map((item) => item.date).filter(Boolean));
  const mealTypes = new Set(planItems.map((item) => mealTypeLabel(item.mealType)).filter(Boolean));
  const missingCount = planItems.reduce((sum, item) => sum + mealPlanMissingIngredientCount(item), 0);
  const pureCreate = isPureCreateOperations(operations);
  const actionCounts = operations.reduce<Record<string, number>>((counts, operation) => {
    const label = mealPlanActionLabel(asText(operation.action));
    counts[label] = (counts[label] ?? 0) + 1;
    return counts;
  }, {});
  const changeSummary = pureCreate
    ? '新增计划'
    : Object.entries(actionCounts).map(([label, count]) => `${label} ${count} 项`).join('、');
  return [
    { label: '餐食安排', value: `${operations.length} 项` },
    { label: '涉及天数', value: dates.size > 0 ? `${dates.size} 天` : '未填写日期' },
    { label: '餐别', value: mealTypes.size > 0 ? Array.from(mealTypes).join('、') : '未填写餐别' },
    { label: '缺失食材', value: missingCount > 0 ? `${missingCount} 项` : '无' },
    { label: '变更', value: changeSummary },
  ];
}

function resolvedTitle(status: AiApprovalRequest['status'], isMutation: boolean) {
  if (status === 'pending') return isMutation ? '待确认餐食计划变更' : '待确认餐食计划';
  return resolveDraftStatusCopy(status, {
    approved: isMutation ? '餐食计划变更已确认' : '餐食计划已确认',
    rejected: '这份餐食计划没有保存',
    expired: '这份餐食计划建议已过期',
    cancelled: '这份餐食计划草稿已取消',
  });
}

function mealPlanEntryNeedsAttention(entry: Record<string, unknown>): boolean {
  const action = asText(entry.action);
  if (action === 'delete') return true;
  if (action === 'set_status') return false;
  const record = mealPlanItemRecord(recordFrom(entry.payload));
  return !record.foodId || !record.date;
}

export function AiMealPlanDraftView(props: {
  draft: Record<string, unknown>;
  readonly: boolean;
  status: AiApprovalRequest['status'];
  foodOptions: readonly AiResourceOption[];
  ingredientOptions: readonly AiResourceOption[];
  refProducerByKey?: ReadonlyMap<string, RefProducerSummary>;
  onDraftChange: (next: Record<string, unknown>) => void;
  onLoadResourceOptions: AiResourceOptionLoader;
}) {
  const operations = asDraftArray(props.draft.operations);
  const pureCreate = isPureCreateOperations(operations);
  const isMutation = operations.length > 0 && !pureCreate;
  const useCompactRows = props.status === 'pending' && operations.length > COMPACT_LIST_THRESHOLD;
  const [expandedIndices, setExpandedIndices] = useState<number[]>(() => {
    if (operations.length <= COMPACT_LIST_THRESHOLD) return [];
    const initial: number[] = [];
    operations.forEach((entry, index) => {
      if (mealPlanEntryNeedsAttention(entry)) {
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
  const allExpanded = useCompactRows && operations.every((_, index) => expandedIndexSet.has(index));
  const toggleAllExpanded = () => {
    if (allExpanded) {
      setExpandedIndices([]);
    } else {
      setExpandedIndices(operations.map((_, index) => index));
    }
  };
  const summaryItems = mealPlanSummaryItems(operations);
  const mergeRecordPatch = (base: Record<string, unknown>, patch: Record<string, unknown>): Record<string, unknown> => {
    const next: Record<string, unknown> = { ...base };
    for (const [k, v] of Object.entries(patch)) {
      if (v === undefined) {
        delete next[k];
      } else {
        next[k] = v;
      }
    }
    return next;
  };
  const addCreateOperation = (payload: Record<string, unknown>) => {
    const nextIndex = operations.length;
    setExpandedIndices((current) => (current.includes(nextIndex) ? current : [...current, nextIndex]));
    props.onDraftChange({
      ...props.draft,
      operations: [...operations, { action: 'create', payload }],
    });
  };
  const removeOperation = (index: number) => {
    if (operations.length <= 1) return;
    setExpandedIndices((current) => (
      current
        .filter((itemIndex) => itemIndex !== index)
        .map((itemIndex) => (itemIndex > index ? itemIndex - 1 : itemIndex))
    ));
    props.onDraftChange({
      ...props.draft,
      operations: operations.filter((_, itemIndex) => itemIndex !== index),
    });
  };
  const updateOperationPayloadItem = (index: number, patch: Record<string, unknown>) => {
    props.onDraftChange({
      ...props.draft,
      operations: operations.map((operation, operationIndex) => (
        operationIndex === index
          ? { ...operation, payload: mergeRecordPatch(recordFrom(operation.payload), patch) }
          : operation
      )),
    });
  };
  const [expandedMissingIndices, setExpandedMissingIndices] = useState<number[]>([]);
  const toggleMissingExpanded = (index: number) => {
    setExpandedMissingIndices((current) => (
      current.includes(index) ? current.filter((item) => item !== index) : [...current, index]
    ));
  };
  const renderMissingIngredients = (
    item: Record<string, unknown>,
    index: number,
    onChange: (nextItems: MissingIngredient[]) => void,
  ) => {
    const normalizedItems = normalizeMealPlanIngredientItems(
      item.missingIngredientItems ?? item.missing_ingredient_items ?? item.missingIngredients ?? item.missing_ingredients,
      [...props.ingredientOptions],
    );
    const isMissingOpen = normalizedItems.length > 0 || expandedMissingIndices.includes(index);
    if (!isMissingOpen) {
      return (
        <div className="ai-meal-plan-missing-collapsed">
          <button
            type="button"
            className="ghost-button ai-meal-plan-missing-toggle"
            aria-expanded={false}
            onClick={() => toggleMissingExpanded(index)}
          >
            <span>缺少食材提醒（无）</span>
            <small>{props.readonly ? '查看' : '按需补充'}</small>
          </button>
        </div>
      );
    }
    return (
      <AiDraftImpactNote tone={normalizedItems.length > 0 ? 'warning' : 'neutral'} title="缺少食材提醒">
        <p>这里只提醒计划中缺少的食材，不会修改库存或加入采购清单。</p>
        <IngredientQuantityPicker
          label="缺失食材"
          items={normalizedItems}
          disabled={props.readonly}
          selectedOptions={[...props.ingredientOptions]}
          loadOptions={props.onLoadResourceOptions}
          onChange={onChange}
        />
      </AiDraftImpactNote>
    );
  };
  const renderPlanPreviewCard = (item: Record<string, unknown>, index: number, badge: string) => {
    const record = mealPlanItemRecord(item);
    const isRefFood = isRefToken(record.foodId);
    const previewOption = isRefFood
      ? null
      : findResourceOption(props.foodOptions, { id: record.foodId, name: record.title });
    const resolvedTitle = record.title
      || previewOption?.label
      || (isRefFood ? resolveRefProducerLabel(record.foodId, props.refProducerByKey, '前置新建食物') : '未选择食物');
    return (
      <AiDraftItemCard
        key={`${badge}-${record.date}-${resolvedTitle}-${index}`}
        title={resolvedTitle}
        summary={[record.date, mealTypeLabel(record.mealType)].filter(Boolean).join(' · ') || '未安排餐食'}
        leading={record.foodId || record.title
          ? <AiDraftEntityThumb imageUrl={previewOption?.imageUrl} category={previewOption?.description} name={resolvedTitle} />
          : <AiDraftVisualBadge icon="missing" tone="warning" />}
        status={badge}
        className="ai-meal-plan-preview-card"
      >
        <p>{isRefFood ? '将自动关联前置新建食物' : (record.foodId ? '已选择食物' : '请选择食物')}</p>
        {record.reason ? <p className="ai-meal-plan-preview-note">{record.reason}</p> : null}
      </AiDraftItemCard>
    );
  };
  const renderEditablePlanItem = (
    item: Record<string, unknown>,
    index: number,
    patchItem: (patch: Record<string, unknown>) => void,
    options: { badge: string; before?: Record<string, unknown>; removable?: boolean; onRemove?: () => void },
  ) => {
    const record = mealPlanItemRecord(item);
    const isRefFood = isRefToken(record.foodId);
    const selectedFood = isRefFood
      ? null
      : (props.foodOptions.find((option) => option.id === record.foodId) ?? null);
    const missingCount = mealPlanMissingIngredientCount(item);
    const needsAttention = !record.foodId || !record.date;
    const refFoodLabel = isRefFood
      ? resolveRefProducerLabel(record.foodId, props.refProducerByKey, '前置新建食物')
      : '';
    const itemTitle = record.title || selectedFood?.label || (isRefFood ? refFoodLabel : '未选择食物');
    const itemSummary = [record.date, mealTypeLabel(record.mealType)].filter(Boolean).join(' · ') || '未安排餐食';
    const compactSummary = [
      record.date,
      mealTypeLabel(record.mealType),
      missingCount > 0 ? `缺 ${missingCount} 项食材` : '',
    ].filter(Boolean).join(' · ') || '未安排餐食';
    const footer = options.removable && !props.readonly ? (
      <button className="ghost-button ai-draft-remove-button" type="button" onClick={options.onRemove}>移除这项安排</button>
    ) : undefined;
    const body = (
      <>
        <p>{isRefFood ? '将自动关联前置新建食物' : (selectedFood?.description || (record.foodId ? '已选择食物' : '请选择食物'))}</p>
        {options.before ? (
          <AiDraftImpactNote tone="plan" title="原内容与调整后">
            <p>当前：{[asText(options.before.date), mealTypeLabel(options.before.mealType), asText(options.before.title)].filter(Boolean).join(' · ') || '还没有记录'}</p>
            <p>调整后：{[record.date, mealTypeLabel(record.mealType), itemTitle].filter(Boolean).join(' · ') || '还没有填写'}</p>
          </AiDraftImpactNote>
        ) : null}
        <div className="ai-meal-plan-item-top">
          <label className="ai-resource-field ai-resource-field-date">
            <span>日期</span>
            <DatePickerField
              ariaLabel="计划日期"
              value={record.date}
              required
              disabled={props.readonly}
              leadingIcon={<ResourceSelectIcon kind="calendar" />}
              onChange={(date) => patchItem({ date })}
            />
          </label>
          <ApprovalSelectField label="餐别" value={record.mealType} disabled={props.readonly} options={AI_MEAL_TYPE_OPTIONS} icon="meal" onChange={(mealType) => patchItem({ mealType })} />
        </div>
        {isRefFood ? (
          <div className="ai-resource-field">
            <span>食物</span>
            <p className="ai-approval-compare-copy">
              {refFoodLabel && refFoodLabel !== '前置新建食物'
                ? `${refFoodLabel}（将自动关联前置新建食物）`
                : '将自动关联前置新建食物'}
            </p>
          </div>
        ) : (
          <AiSearchableResourceSelect
            kind="food"
            label="食物"
            value={record.foodId}
            selectedLabel={record.title || selectedFood?.label || ''}
            placeholder="搜索食物"
            disabled={props.readonly}
            selectedOption={selectedFood}
            loadOptions={props.onLoadResourceOptions}
            onSelect={(option) => patchItem({ foodId: option.id, food_id: undefined, recipeId: undefined, recipe_id: undefined, title: option.label })}
          />
        )}
        {renderMissingIngredients(item, index, (nextItems) => patchItem({
          missingIngredientItems: nextItems,
          missingIngredients: nextItems.map((ingredient) => ingredient.name),
        }))}
        <label className="ai-resource-field ai-meal-plan-reason-field">
          <span>安排原因</span>
          <textarea className="text-input" rows={2} value={record.reason} disabled={props.readonly} placeholder="安排原因" onChange={(event) => patchItem({ reason: event.target.value })} />
        </label>
      </>
    );

    const foodOption = selectedFood ?? findResourceOption(props.foodOptions, { id: record.foodId, name: itemTitle });
    const leading = needsAttention
      ? <AiDraftVisualBadge icon="missing" tone="warning" />
      : <AiDraftEntityThumb imageUrl={foodOption?.imageUrl} category={foodOption?.description} name={itemTitle} />;

    if (useCompactRows) {
      return (
        <AiDraftDisclosureRow
          key={`${options.badge}-${index}`}
          title={itemTitle}
          summary={compactSummary}
          leading={leading}
          tone={needsAttention ? 'warning' : 'plan'}
          badge={(
            <StatusBadge size="compact" tone={needsAttention ? 'warning' : 'plan'}>
              {needsAttention ? '需补充' : options.badge}
            </StatusBadge>
          )}
          expanded={expandedIndexSet.has(index)}
          onToggle={() => toggleIndexExpanded(index)}
          footer={footer}
          className="ai-meal-plan-item-card"
        >
          {body}
        </AiDraftDisclosureRow>
      );
    }

    return (
      <AiDraftItemCard
        key={`${options.badge}-${record.date}-${record.title}-${index}`}
        title={itemTitle}
        summary={itemSummary}
        leading={leading}
        status={options.badge}
        className="ai-meal-plan-item-card"
        footer={footer}
      >
        {body}
      </AiDraftItemCard>
    );
  };

  if (props.status !== 'pending') {
    return (
      <div className="ai-recipe-editor ai-confirmation-editor ai-meal-plan-draft-editor">
        <AiDraftResolvedSummary
          status={normalizeDraftResolvedStatus(props.status)}
          title={resolvedTitle(props.status, isMutation)}
          summary={resolveDraftStatusCopy(props.status, {
            approved: isMutation ? `已按确认执行 ${operations.length} 项计划变更` : `已按确认保存 ${operations.length} 项餐食安排`,
            rejected: isMutation ? `已拒绝，${operations.length} 项计划变更未执行` : `已拒绝，${operations.length} 项餐食安排未保存`,
            expired: isMutation ? `已过期，${operations.length} 项计划变更未执行` : `已过期，${operations.length} 项餐食安排未保存`,
            cancelled: isMutation ? `已取消，${operations.length} 项计划变更未执行` : `已取消，${operations.length} 项餐食安排未保存`,
          })}
          className="ai-meal-plan-summary-card"
        >
          <dl className="ai-draft-summary-items">
            {summaryItems.map((item) => (
              <div key={item.label} className="ai-draft-summary-item"><dt>{item.label}</dt><dd>{item.value}</dd></div>
            ))}
          </dl>
        </AiDraftResolvedSummary>
        <AiDraftSection title="餐食安排预览" description="下面展示本次建议的餐食安排。">
          {operations.map((operation, index) => (
            renderPlanPreviewCard(
              { ...recordFrom(operation.before), ...recordFrom(operation.payload) },
              index,
              pureCreate ? '计划' : mealPlanActionLabel(asText(operation.action)),
            )
          ))}
        </AiDraftSection>
      </div>
    );
  }

  const sectionAction = (useCompactRows || (pureCreate && !props.readonly)) ? (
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
      {pureCreate && !props.readonly ? (
        <button className="ghost-button ai-draft-add-button" type="button" onClick={() => addCreateOperation({ date: todayKey(), mealType: 'dinner', title: '', foodId: '', reason: '', missingIngredients: [] })}>添加餐食安排</button>
      ) : null}
    </div>
  ) : null;

  return (
    <div className="ai-recipe-editor ai-confirmation-editor ai-meal-plan-draft-editor">
      <AiDraftSummaryCard
        title={resolvedTitle(props.status, isMutation)}
        items={summaryItems}
        className="ai-meal-plan-summary-card"
      />
      <AiDraftImpactNote tone="plan" title="确认后">
        {isMutation ? '会按下方内容新增、修改、删除或更新计划状态。' : '会保存正式餐食计划，不会添加新的食物。'}
      </AiDraftImpactNote>
      <AiDraftSection
        title="餐食安排"
        description={useCompactRows
          ? '条目较多，默认折叠展示摘要，点击任意条目可展开修改。'
          : (isMutation ? '按操作逐项核对将保存的计划变更。' : '每项餐食安排都需要选择食物。')}
        action={sectionAction}
      >
        {operations.map((operation, index) => {
          const action = asText(operation.action);
          const payload = recordFrom(operation.payload);
          const before = recordFrom(operation.before);
          if (action === 'set_status') {
            const title = asText(before.title) || asText(operation.targetId) || '餐食安排';
            const summary = [asText(before.date), mealTypeLabel(before.mealType)].filter(Boolean).join(' · ') || '餐食安排';
            const content = (
              <>
                <p>状态：{mealPlanStatusLabel(before.status)} → {mealPlanStatusLabel(payload.status)}</p>
                <ApprovalSelectField label="计划状态" value={asText(payload.status, 'planned')} disabled={props.readonly} options={PLAN_STATUS_OPTIONS} icon="meal" onChange={(status) => updateOperationPayloadItem(index, { status })} />
                <label className="ai-resource-field ai-meal-plan-reason-field">
                  <span>补充说明</span>
                  <textarea className="text-input" rows={2} value={asText(payload.reason)} disabled={props.readonly} placeholder="可选，说明完成或跳过原因" onChange={(event) => updateOperationPayloadItem(index, { reason: event.target.value })} />
                </label>
              </>
            );
            if (useCompactRows) {
              return (
                <AiDraftDisclosureRow
                  key={`${action}-${asText(operation.targetId)}-${index}`}
                  title={title}
                  summary={`${summary} · ${mealPlanStatusLabel(before.status)} → ${mealPlanStatusLabel(payload.status)}`}
                  tone="plan"
                  badge={<StatusBadge size="compact" tone="plan">{mealPlanActionLabel(action)}</StatusBadge>}
                  expanded={expandedIndexSet.has(index)}
                  onToggle={() => toggleIndexExpanded(index)}
                  className="ai-meal-plan-item-card"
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
                status={mealPlanActionLabel(action)}
                className="ai-meal-plan-item-card"
              >
                {content}
              </AiDraftItemCard>
            );
          }
          if (action === 'delete') {
            const title = asText(before.title) || asText(operation.targetId) || '餐食安排';
            const summary = [asText(before.date), mealTypeLabel(before.mealType)].filter(Boolean).join(' · ') || '餐食安排';
            const content = (
              <>
                <p>确认后只删除这项餐食安排，不删除食物。</p>
                <AiDraftImpactNote tone="danger" title="删除影响">
                  <p>删除餐食安排：{[asText(before.date), mealTypeLabel(before.mealType), asText(before.title)].filter(Boolean).join(' · ') || asText(operation.targetId)}</p>
                  <p>不会删除食物；如有关联餐食记录，请在确认前核对。</p>
                </AiDraftImpactNote>
                <label className="ai-resource-field ai-meal-plan-reason-field">
                  <span>删除原因</span>
                  <textarea className="text-input" rows={2} value={asText(payload.reason)} disabled={props.readonly} placeholder="可选，说明删除原因" onChange={(event) => updateOperationPayloadItem(index, { reason: event.target.value })} />
                </label>
              </>
            );
            if (useCompactRows) {
              return (
                <AiDraftDisclosureRow
                  key={`${action}-${asText(operation.targetId)}-${index}`}
                  title={title}
                  summary={summary}
                  tone="danger"
                  badge={<StatusBadge size="compact" tone="danger">{mealPlanActionLabel(action)}</StatusBadge>}
                  expanded={expandedIndexSet.has(index)}
                  onToggle={() => toggleIndexExpanded(index)}
                  className="ai-meal-plan-item-card is-danger"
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
                status={mealPlanActionLabel(action)}
                tone="danger"
                className="ai-meal-plan-item-card is-danger"
              >
                {content}
              </AiDraftItemCard>
            );
          }
          return renderEditablePlanItem(payload, index, (patch) => updateOperationPayloadItem(index, patch), {
            badge: mealPlanActionLabel(action),
            before: action === 'update' ? before : undefined,
            removable: pureCreate && operations.length > 1,
            onRemove: pureCreate ? () => removeOperation(index) : undefined,
          });
        })}
      </AiDraftSection>
    </div>
  );
}
