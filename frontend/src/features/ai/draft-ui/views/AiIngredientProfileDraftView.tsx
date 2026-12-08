import { useState } from 'react';
import type { AiApprovalRequest } from '../../../../api/types';
import { StatusBadge } from '../../../../components/ui-kit';
import { buildUnitPresetOptions, INVENTORY_STORAGE_PRESETS } from '../../../../components/ingredients/ingredientWorkspaceForms';
import { getIngredientEditorCategoryPresets } from '../../../../components/ingredients/workspaceModel';
import {
  ApprovalComboboxField,
  ApprovalSelectField,
} from '../../approvals/AiApprovalFields';
import { asDraftArray, asNumber, asText } from '../../approvals/aiDraftValueUtils';
import { AiDraftDisclosureRow } from '../AiDraftDisclosureRow';
import { AiDraftImpactNote } from '../AiDraftImpactNote';
import { AiDraftItemCard } from '../AiDraftItemCard';
import { AiDraftResolvedSummary } from '../AiDraftResolvedSummary';
import { AiDraftSection } from '../AiDraftSection';
import { AiDraftSummaryCard } from '../AiDraftSummaryCard';
import { AiDraftEntityThumb, AiDraftVisualBadge } from '../AiDraftVisualBadge';
import { normalizeDraftResolvedStatus, resolveDraftStatusCopy } from '../aiDraftStatusModel';

const COMPACT_LIST_THRESHOLD = 3;

const INGREDIENT_CATEGORY_OPTIONS = getIngredientEditorCategoryPresets().map((item) => ({
  value: item.label,
  label: item.label,
  description: [item.defaultStorage, item.defaultUnit ? `默认 ${item.defaultUnit}` : ''].filter(Boolean).join(' · '),
}));

const STORAGE_OPTIONS = INVENTORY_STORAGE_PRESETS.map((storage) => ({
  value: storage,
  label: storage,
}));

const EXPIRY_MODE_OPTIONS = [
  { value: 'days', label: '按购买后天数' },
  { value: 'manual_date', label: '加入库存时填写到期日' },
  { value: 'none', label: '不设置到期日' },
];

type DraftRecord = Record<string, unknown>;

function recordFrom(value: unknown): DraftRecord {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as DraftRecord
    : {};
}

function expiryModeLabel(value: unknown) {
  switch (asText(value, 'none')) {
    case 'days':
      return '按购买后天数';
    case 'manual_date':
      return '加入库存时填写到期日';
    case 'none':
      return '不设置到期日';
    default:
      return asText(value) || '不设置到期日';
  }
}

function expirySummary(payload: DraftRecord) {
  const mode = asText(payload.default_expiry_mode, 'none');
  if (mode === 'days') {
    const days = asNumber(payload.default_expiry_days, 0);
    return days > 0 ? `${days} 天` : '未填写保质期天数';
  }
  return expiryModeLabel(mode);
}

function lowStockSummary(payload: DraftRecord) {
  const threshold = payload.default_low_stock_threshold;
  if (threshold === null || threshold === undefined || threshold === '') return '不提醒';
  const unit = asText(payload.default_unit);
  return `${String(threshold)}${unit ? ` ${unit}` : ''}`;
}

function conversionSummary(value: unknown, defaultUnit: string) {
  const conversions = asDraftArray(value);
  if (conversions.length === 0) return '未设置其他单位';
  return conversions.map((item) => {
    const unit = asText(item.unit);
    const ratio = item.ratio_to_default;
    const ratioText = typeof ratio === 'number' && Number.isFinite(ratio) ? String(ratio) : asText(ratio);
    return `${unit || '其他单位'} = ${ratioText || '?'}${defaultUnit ? ` ${defaultUnit}` : ''}`;
  }).join('、');
}

function actionLabel(action: string) {
  return action === 'update' ? '修改' : '新增';
}

function resolvedTitle(status: AiApprovalRequest['status'], action: string) {
  return resolveDraftStatusCopy(status, {
    approved: `${action === 'update' ? '已更新' : '已添加'}食材信息`,
    rejected: '这份食材信息没有保存',
    expired: '这份食材信息建议已过期',
    cancelled: '这份食材信息建议已取消',
  });
}

function profileSummaryItems(payload: DraftRecord, before: DraftRecord) {
  const defaultUnit = asText(payload.default_unit);
  return [
    { label: '食材名称', value: asText(payload.name) || asText(before.name) || '未命名食材' },
    { label: '分类', value: asText(payload.category) || asText(before.category) || '未填写' },
    { label: '默认单位', value: defaultUnit || asText(before.default_unit) || '未填写' },
    { label: '默认存放', value: asText(payload.default_storage) || asText(before.default_storage) || '未填写' },
    { label: '保质期', value: expirySummary(payload) },
    { label: '低库存提醒值', value: lowStockSummary(payload) },
    { label: '单位换算', value: conversionSummary(payload.unit_conversions, defaultUnit) },
  ];
}

function IngredientProfileFields(props: {
  payload: DraftRecord;
  readonly: boolean;
  onPayloadChange: (patch: DraftRecord) => void;
}) {
  const defaultUnit = asText(props.payload.default_unit);
  const expiryMode = asText(props.payload.default_expiry_mode, 'none');
  const unitConversions = asDraftArray(props.payload.unit_conversions);
  const defaultUnitOptions = buildUnitPresetOptions(defaultUnit).map((unit) => ({ value: unit, label: unit }));

  const updateUnitConversion = (index: number, patch: DraftRecord) => {
    props.onPayloadChange({
      unit_conversions: unitConversions.map((item, itemIndex) => (
        itemIndex === index ? { ...item, ...patch } : item
      )),
    });
  };

  const removeUnitConversion = (index: number) => {
    props.onPayloadChange({
      unit_conversions: unitConversions.filter((_, itemIndex) => itemIndex !== index),
    });
  };

  const addUnitConversion = () => {
    props.onPayloadChange({
      unit_conversions: [...unitConversions, { unit: '', ratio_to_default: 1 }],
    });
  };

  return (
    <>
      <AiDraftSection
        title="核心信息"
        description="用于搜索食材库，方便后续匹配菜谱和库存。"
        className="ai-ingredient-profile-section"
      >
        <div className="ai-confirmation-grid">
          <label className="ai-resource-field ai-confirmation-full-width">
            <span>食材名称</span>
            <input
              className="text-input"
              value={asText(props.payload.name)}
              disabled={props.readonly}
              onChange={(event) => props.onPayloadChange({ name: event.target.value })}
            />
          </label>
          <ApprovalComboboxField
            label="分类"
            value={asText(props.payload.category)}
            disabled={props.readonly}
            options={INGREDIENT_CATEGORY_OPTIONS}
            placeholder="选择分类或自定义"
            onChange={(category) => props.onPayloadChange({ category })}
          />
          <ApprovalComboboxField
            label="默认单位"
            value={defaultUnit}
            disabled={props.readonly}
            options={defaultUnitOptions}
            placeholder="选择单位或自定义"
            onChange={(nextUnit) => props.onPayloadChange({ default_unit: nextUnit })}
          />
        </div>
      </AiDraftSection>
      <AiDraftSection
        title="库存与到期提醒"
        description="存放位置与提醒会作为新增库存时的默认设置，加入库存时仍可单独调整。"
        className="ai-ingredient-profile-section"
      >
        <div className="ai-confirmation-grid ai-confirmation-grid-three">
          <ApprovalComboboxField
            label="默认存放"
            value={asText(props.payload.default_storage)}
            disabled={props.readonly}
            options={STORAGE_OPTIONS}
            placeholder="选择存放位置"
            onChange={(defaultStorage) => props.onPayloadChange({ default_storage: defaultStorage })}
          />
          <ApprovalSelectField
            label="到期日设置方式"
            value={expiryMode}
            disabled={props.readonly}
            options={EXPIRY_MODE_OPTIONS}
            icon="calendar"
            onChange={(defaultExpiryMode) => props.onPayloadChange({
              default_expiry_mode: defaultExpiryMode,
              default_expiry_days: defaultExpiryMode === 'days' ? props.payload.default_expiry_days ?? 1 : null,
            })}
          />
          {expiryMode === 'days' ? (
            <label className="ai-resource-field">
              <span>默认保质期天数</span>
              <input
                className="text-input"
                type="number"
                min={1}
                step={1}
                value={props.payload.default_expiry_days == null ? '' : String(props.payload.default_expiry_days)}
                disabled={props.readonly}
                placeholder="例如 7"
                onChange={(event) => props.onPayloadChange({
                  default_expiry_days: event.target.value ? Number(event.target.value) : null,
                })}
              />
            </label>
          ) : (
            <div className="ai-resource-field ai-ingredient-profile-field-note">
              <span>默认保质期天数</span>
              <strong>{expiryMode === 'manual_date' ? '加入库存时填写到期日' : '不设置默认到期日'}</strong>
            </div>
          )}
        </div>
        <label className="ai-resource-field ai-ingredient-profile-low-stock">
          <span>低库存提醒值</span>
          <div className="ai-inline-unit-input">
            <input
              className="text-input"
              type="number"
              min={0.1}
              step="0.1"
              value={props.payload.default_low_stock_threshold == null ? '' : String(props.payload.default_low_stock_threshold)}
              disabled={props.readonly}
              placeholder="留空则不提醒"
              onChange={(event) => props.onPayloadChange({
                default_low_stock_threshold: event.target.value ? Number(event.target.value) : null,
              })}
            />
            {defaultUnit ? <span>{defaultUnit}</span> : null}
          </div>
          <small>当可用库存低于这个数量时提醒；如果不需要提醒，可以留空。</small>
        </label>
      </AiDraftSection>
      <AiDraftSection
        title="高级设置"
        description="如果平时会用“袋、盒”等单位，可以在这里设置换算；不确定时先留空。"
        collapsible
        defaultExpanded={unitConversions.length > 0 || Boolean(asText(props.payload.notes).trim())}
        collapsedHint="未设置其他单位换算或备注，需要时可展开补充。"
        className="ai-ingredient-profile-section"
      >
        <div className="ai-ingredient-profile-conversion-list">
          {unitConversions.length > 0 ? unitConversions.map((item, index) => (
            <AiDraftItemCard
              key={index}
              title={asText(item.unit) || `其他单位 ${index + 1}`}
              summary={`${asText(item.unit) || '其他单位'} = ${item.ratio_to_default == null ? '?' : String(item.ratio_to_default)}${defaultUnit ? ` ${defaultUnit}` : ''}`}
              status="单位换算"
              className="ai-ingredient-profile-conversion-row"
              footer={!props.readonly ? (
                <button
                  className="ghost-button ai-draft-remove-button ai-ingredient-profile-remove-conversion"
                  type="button"
                  onClick={() => removeUnitConversion(index)}
                >
                  移除
                </button>
              ) : undefined}
            >
              <div className="ai-ingredient-profile-conversion-fields">
                <ApprovalComboboxField
                  label="其他单位"
                  value={asText(item.unit)}
                  disabled={props.readonly}
                  options={buildUnitPresetOptions(asText(item.unit)).map((unit) => ({ value: unit, label: unit }))}
                  placeholder="选择其他单位"
                  onChange={(unit) => updateUnitConversion(index, { unit })}
                />
                <label className="ai-resource-field">
                  <span>换算为多少默认单位</span>
                  <div className="ai-inline-unit-input">
                    <input
                      className="text-input"
                      type="number"
                      min={0.1}
                      step="0.1"
                      value={item.ratio_to_default == null ? '' : String(item.ratio_to_default)}
                      disabled={props.readonly}
                      placeholder="例如 500"
                      onChange={(event) => updateUnitConversion(index, {
                        ratio_to_default: event.target.value ? Number(event.target.value) : null,
                      })}
                    />
                    {defaultUnit ? <span>{defaultUnit}</span> : null}
                  </div>
                </label>
              </div>
            </AiDraftItemCard>
          )) : (
            <p className="ai-ingredient-profile-empty-conversion">未设置其他单位。</p>
          )}
          {!props.readonly ? (
            <button className="ghost-button ai-ingredient-profile-add-conversion" type="button" onClick={addUnitConversion}>
              添加其他单位
            </button>
          ) : null}
        </div>
        <label className="ai-resource-field ai-confirmation-copy-field">
          <span>备注</span>
          <textarea
            className="text-input"
            rows={3}
            value={asText(props.payload.notes)}
            disabled={props.readonly}
            placeholder="补充采购、保存或使用习惯"
            onChange={(event) => props.onPayloadChange({ notes: event.target.value })}
          />
        </label>
      </AiDraftSection>
    </>
  );
}

function AiIngredientProfileBatchDraftView(props: {
  draft: DraftRecord;
  operations: DraftRecord[];
  readonly: boolean;
  status: AiApprovalRequest['status'];
  onDraftChange: (next: DraftRecord) => void;
}) {
  const useCompactRows = props.status === 'pending' && props.operations.length > COMPACT_LIST_THRESHOLD;
  const [expandedIndices, setExpandedIndices] = useState<number[]>(() => {
    if (props.operations.length <= COMPACT_LIST_THRESHOLD) return [];
    const initial: number[] = [];
    props.operations.forEach((operation, index) => {
      const payload = recordFrom(operation.payload);
      if (!asText(payload.name).trim() || !asText(payload.default_unit).trim() || !asText(payload.default_storage).trim()) {
        initial.push(index);
      }
    });
    return initial;
  });
  const expandedSet = new Set(expandedIndices);
  const toggleIndex = (index: number) => {
    setExpandedIndices((current) => (
      current.includes(index) ? current.filter((i) => i !== index) : [...current, index]
    ));
  };
  const allExpanded = useCompactRows && props.operations.every((_, index) => expandedSet.has(index));
  const toggleAllExpanded = () => {
    setExpandedIndices(allExpanded ? [] : props.operations.map((_, index) => index));
  };

  const names = props.operations.map((operation) => {
    const opPayload = recordFrom(operation.payload);
    const opBefore = recordFrom(operation.before);
    return asText(opPayload.name) || asText(opBefore.name);
  }).filter(Boolean);
  const allUpdates = props.operations.every((operation) => asText(operation.action) === 'update');
  const allCreates = props.operations.every((operation) => asText(operation.action) === 'create');
  const batchActionLabel = allUpdates ? '将修改' : allCreates ? '将添加' : '将处理';
  const batchItems = [
    { label: '食材信息', value: `${props.operations.length} 项` },
    { label: props.status === 'pending' ? batchActionLabel : '涉及食材', value: names.join('、') || '食材' },
  ];
  const updatePayload = (index: number, patch: DraftRecord) => {
    props.onDraftChange({
      ...props.draft,
      operations: props.operations.map((operation, operationIndex) => (
        operationIndex === index
          ? { ...operation, payload: { ...recordFrom(operation.payload), ...patch } }
          : operation
      )),
    });
  };

  if (props.status !== 'pending') {
    const approvedLabel = allUpdates
      ? `已更新 ${props.operations.length} 项食材`
      : allCreates
        ? `已添加 ${props.operations.length} 项食材`
        : `已处理 ${props.operations.length} 项食材`;
    const title = resolveDraftStatusCopy(props.status, {
      approved: approvedLabel,
      rejected: '这些食材信息没有保存',
      expired: '这组食材建议已过期',
      cancelled: '这组食材建议已取消',
    });
    return (
      <div className="ai-recipe-editor ai-confirmation-editor ai-ingredient-profile-draft-editor">
        <AiDraftResolvedSummary
          status={normalizeDraftResolvedStatus(props.status)}
          title={title}
          summary={names.join('、') || '食材'}
          className="ai-ingredient-profile-summary-card"
        >
          <dl className="ai-draft-summary-items">
            {batchItems.map((item) => (
              <div key={item.label} className="ai-draft-summary-item">
                <dt>{item.label}</dt>
                <dd>{item.value}</dd>
              </div>
            ))}
          </dl>
        </AiDraftResolvedSummary>
      </div>
    );
  }

  return (
    <div className="ai-recipe-editor ai-confirmation-editor ai-ingredient-profile-draft-editor">
      <AiDraftSummaryCard
        title={allUpdates ? '待确认批量修改食材' : allCreates ? '待确认批量添加食材' : '待确认批量处理食材'}
        items={batchItems}
        className="ai-ingredient-profile-summary-card"
      />
      <AiDraftImpactNote tone="plan" title="确认后">
        <p>
          {allUpdates
            ? `会一次更新这 ${props.operations.length} 项食材的默认设置，不直接修改已有库存。`
            : `会一次把 ${props.operations.length} 项食材写入食材库，不会记录库存数量。`}
        </p>
      </AiDraftImpactNote>
      {useCompactRows ? (
        <AiDraftSection
          title={allUpdates ? '待修改食材列表' : '待添加食材列表'}
          description="条目较多，默认折叠展示摘要，点击任意食材可展开修改。"
          action={(
            <button
              type="button"
              className="ghost-button ai-draft-expand-all-button"
              aria-pressed={allExpanded}
              onClick={toggleAllExpanded}
            >
              {allExpanded ? '收起全部' : '展开全部'}
            </button>
          )}
        >
          {props.operations.map((operation, index) => {
            const payload = recordFrom(operation.payload);
            const opAction = asText(operation.action, 'create');
            const name = asText(payload.name) || `食材 ${index + 1}`;
            const unit = asText(payload.default_unit);
            const storage = asText(payload.default_storage);
            const category = asText(payload.category);
            const needsAttention = !asText(payload.name).trim() || !unit.trim() || !storage.trim();
            const itemLeading = needsAttention
              ? <AiDraftVisualBadge icon="missing" tone="warning" />
              : <AiDraftEntityThumb imageUrl={undefined} category={category} name={name} />;
            return (
              <AiDraftDisclosureRow
                key={asText(operation.operationId) || String(index)}
                title={name}
                summary={[category, unit ? `单位 ${unit}` : '', storage].filter(Boolean).join(' · ') || '待补充信息'}
                leading={itemLeading}
                tone={needsAttention ? 'warning' : 'plan'}
                badge={(
                  <StatusBadge size="compact" tone={needsAttention ? 'warning' : 'plan'}>
                    {needsAttention ? '需补充' : (opAction === 'update' ? '将修改' : '将添加')}
                  </StatusBadge>
                )}
                expanded={expandedSet.has(index)}
                onToggle={() => toggleIndex(index)}
                className="ai-ingredient-profile-batch-item"
              >
                <IngredientProfileFields
                  payload={payload}
                  readonly={props.readonly}
                  onPayloadChange={(patch) => updatePayload(index, patch)}
                />
              </AiDraftDisclosureRow>
            );
          })}
        </AiDraftSection>
      ) : props.operations.map((operation, index) => {
        const payload = recordFrom(operation.payload);
        const opAction = asText(operation.action, 'create');
        return (
          <AiDraftItemCard
            key={asText(operation.operationId) || String(index)}
            title={`食材 ${index + 1}`}
            summary={asText(payload.name) || '未填写食材名称'}
            status={opAction === 'update' ? '将修改' : '将添加'}
            className="ai-ingredient-profile-batch-item"
          >
            <IngredientProfileFields
              payload={payload}
              readonly={props.readonly}
              onPayloadChange={(patch) => updatePayload(index, patch)}
            />
          </AiDraftItemCard>
        );
      })}
    </div>
  );
}

export function AiIngredientProfileDraftView(props: {
  draft: DraftRecord;
  readonly: boolean;
  status: AiApprovalRequest['status'];
  onDraftChange: (next: DraftRecord) => void;
}) {
  const operations = asDraftArray(props.draft.operations);

  if (operations.length > 1) {
    return (
      <AiIngredientProfileBatchDraftView
        draft={props.draft}
        operations={operations}
        readonly={props.readonly}
        status={props.status}
        onDraftChange={props.onDraftChange}
      />
    );
  }

  const singleOperation = operations[0] ?? {};
  const action = asText(singleOperation.action, 'create');
  const payload = recordFrom(singleOperation.payload);
  const before = recordFrom(singleOperation.before);
  const items = profileSummaryItems(payload, before);
  const updatePayload = (patch: DraftRecord) => {
    const nextOperation: DraftRecord = {
      ...singleOperation,
      action,
      payload: { ...payload, ...patch },
    };
    props.onDraftChange({ ...props.draft, operations: [nextOperation] });
  };
  const confirmationCopy = action === 'update'
    ? '只更新食材的默认设置，不直接修改已有库存。'
    : '确认后会把食材添加到当前家庭的食材库，不会记录库存数量。';

  if (props.status !== 'pending') {
    return (
      <div className="ai-recipe-editor ai-confirmation-editor ai-ingredient-profile-draft-editor">
        <AiDraftResolvedSummary
          status={normalizeDraftResolvedStatus(props.status)}
          title={resolvedTitle(props.status, action)}
          summary={asText(payload.name) || asText(before.name) || '食材信息'}
          className="ai-ingredient-profile-summary-card"
        >
          <dl className="ai-draft-summary-items">
            {items.map((item) => (
              <div key={item.label} className="ai-draft-summary-item">
                <dt>{item.label}</dt>
                <dd>{item.value}</dd>
              </div>
            ))}
          </dl>
          {asText(payload.notes) ? <p className="ai-ingredient-profile-summary-note">{asText(payload.notes)}</p> : null}
        </AiDraftResolvedSummary>
      </div>
    );
  }

  return (
    <div className="ai-recipe-editor ai-confirmation-editor ai-ingredient-profile-draft-editor">
      <AiDraftSummaryCard
        title={`待确认${actionLabel(action)}食材`}
        items={items}
        className="ai-ingredient-profile-summary-card"
      >
        {asText(payload.notes) ? <p className="ai-ingredient-profile-summary-note">{asText(payload.notes)}</p> : null}
      </AiDraftSummaryCard>
      <AiDraftImpactNote tone="plan" title="确认后">
        <p>{confirmationCopy}</p>
      </AiDraftImpactNote>
      {action === 'update' ? (
        <AiDraftImpactNote tone="plan" title="原内容与调整后" className="ai-ingredient-profile-before-after">
          <p>当前：{[asText(before.name), asText(before.category), asText(before.default_unit), asText(before.default_storage)].filter(Boolean).join(' · ') || '还没有记录'}</p>
          <p>调整后：{[asText(payload.name), asText(payload.category), asText(payload.default_unit), asText(payload.default_storage)].filter(Boolean).join(' · ') || '还没有填写'}</p>
          <p>只更新食材的默认设置，不直接修改已有库存。</p>
        </AiDraftImpactNote>
      ) : null}
      <IngredientProfileFields payload={payload} readonly={props.readonly} onPayloadChange={updatePayload} />
    </div>
  );
}
