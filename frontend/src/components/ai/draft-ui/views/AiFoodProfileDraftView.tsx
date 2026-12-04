import { useEffect, useState } from 'react';
import type { AiApprovalRequest, Ingredient, IngredientUnitConversion } from '../../../../api/types';
import {
  parseOptionalFoodThreshold,
  validateFoodDefaultUnitAgainstConversions,
} from '../../../foods/FoodWorkspaceModel';
import { INVENTORY_STORAGE_PRESETS } from '../../../ingredients/ingredientWorkspaceForms';
import {
  ApprovalComboboxField,
  ApprovalMultiSelectField,
  ApprovalSelectField,
  type AiResourceOption,
  type AiResourceOptionLoader,
} from '../../AiApprovalFields';
import { asText, draftNumberInputValue } from '../../aiDraftValueUtils';
import { formatFoodStockAmount } from '../../../../lib/foodStockQuantity';
import { AiDraftImpactNote } from '../AiDraftImpactNote';
import { AiDraftItemCard } from '../AiDraftItemCard';
import { AiDraftResolvedSummary } from '../AiDraftResolvedSummary';
import { AiDraftSection } from '../AiDraftSection';
import { AiDraftSummaryCard } from '../AiDraftSummaryCard';
import { AiDraftTagInput, normalizeAiDraftTagValues } from '../AiDraftTagInput';
import { normalizeDraftResolvedStatus, resolveDraftStatusCopy } from '../aiDraftStatusModel';

const MEAL_TYPE_OPTIONS = [
  { value: 'breakfast', label: '早餐' },
  { value: 'lunch', label: '午餐' },
  { value: 'dinner', label: '晚餐' },
  { value: 'snack', label: '加餐' },
];

const FOOD_TYPE_OPTIONS = [
  { value: 'selfMade', label: '家常菜' },
  { value: 'takeout', label: '外卖' },
  { value: 'diningOut', label: '外食' },
  { value: 'readyMade', label: '成品' },
  { value: 'instant', label: '速食' },
  { value: 'packaged', label: '包装食品' },
];

const FOOD_FLAVOR_PRESETS = ['清淡', '酸甜', '香辣', '咸鲜', '奶香', '酥脆', '软糯', '孩子喜欢'];

const STORAGE_OPTIONS = [
  { value: '', label: '未设置' },
  ...INVENTORY_STORAGE_PRESETS.map((storage) => ({
    value: storage,
    label: storage,
  })),
];

const LEGACY_FOOD_STOCK_KEYS = [
  'stock_quantity',
  'stockQuantity',
  'stock_unit',
  'stockUnit',
  'expiry_date',
  'expiryDate',
  'storage_location',
  'storageLocation',
] as const;

function recordFrom(value: unknown) {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function hasAnyKey(obj: Record<string, unknown>, keys: readonly string[]) {
  return keys.some((key) => Object.prototype.hasOwnProperty.call(obj, key));
}

function parseUnitConversions(value: unknown): IngredientUnitConversion[] {
  if (!Array.isArray(value)) return [];
  const items: IngredientUnitConversion[] = [];
  for (const entry of value) {
    if (typeof entry !== 'object' || entry === null || Array.isArray(entry)) continue;
    const rec = entry as Record<string, unknown>;
    const unit = asText(rec.unit).trim();
    const ratio = Number(rec.ratio_to_default ?? rec.ratioToDefault);
    if (unit && Number.isFinite(ratio) && ratio > 0) {
      items.push({ unit, ratio_to_default: ratio });
    }
  }
  return items;
}

function formatUnitConversions(conversions: IngredientUnitConversion[], defaultUnit: string) {
  if (conversions.length === 0) return '未设置';
  const baseUnit = defaultUnit.trim() || '主单位';
  return conversions
    .map((entry) => `1 ${entry.unit} = ${entry.ratio_to_default} ${baseUnit}`)
    .join('、');
}

function foodTypeText(value: string) {
  switch (value) {
    case 'readyMade':
      return '现成食物';
    case 'selfMade':
      return '自制食物';
    case 'instant':
      return '速食';
    case 'packaged':
      return '包装食品';
    case 'takeout':
      return '外卖';
    case 'diningOut':
      return '外食';
    default:
      return value;
  }
}

function mealTypeLabel(value: string) {
  const normalized = value.replace(/^MealType\./i, '').toLowerCase();
  return MEAL_TYPE_OPTIONS.find((option) => option.value === normalized)?.label ?? value;
}

function profileRecord(value: Record<string, unknown>, fallback: Record<string, unknown> = {}) {
  const type = asText(value.type) || asText(fallback.type) || 'readyMade';
  const defaultUnit = hasAnyKey(value, ['default_unit', 'defaultUnit'])
    ? asText(value.default_unit ?? value.defaultUnit).trim()
    : hasAnyKey(value, ['stock_unit', 'stockUnit'])
      ? asText(value.stock_unit ?? value.stockUnit).trim()
      : hasAnyKey(fallback, ['default_unit', 'defaultUnit'])
        ? asText(fallback.default_unit ?? fallback.defaultUnit).trim()
        : (asText(fallback.stock_unit) || asText(fallback.stockUnit)).trim();

  const defaultStorage = hasAnyKey(value, ['default_storage', 'defaultStorage'])
    ? asText(value.default_storage ?? value.defaultStorage).trim()
    : hasAnyKey(value, ['storage_location', 'storageLocation'])
      ? asText(value.storage_location ?? value.storageLocation).trim()
      : hasAnyKey(fallback, ['default_storage', 'defaultStorage'])
        ? asText(fallback.default_storage ?? fallback.defaultStorage).trim()
        : (asText(fallback.storage_location) || asText(fallback.storageLocation)).trim();

  const defaultLowStockThreshold = hasAnyKey(value, ['default_low_stock_threshold', 'defaultLowStockThreshold'])
    ? (value.default_low_stock_threshold ?? value.defaultLowStockThreshold ?? null)
    : (fallback.default_low_stock_threshold ?? fallback.defaultLowStockThreshold ?? null);

  const linkedIngredientId = hasAnyKey(value, ['linked_ingredient_id', 'linkedIngredientId'])
    ? asText(value.linked_ingredient_id ?? value.linkedIngredientId).trim()
    : asText(fallback.linked_ingredient_id ?? fallback.linkedIngredientId).trim();

  const unitConversions = hasAnyKey(value, ['unit_conversions', 'unitConversions'])
    ? parseUnitConversions(value.unit_conversions ?? value.unitConversions)
    : parseUnitConversions(fallback.unit_conversions ?? fallback.unitConversions);

  const legacyStockQuantity = value.stock_quantity ?? value.stockQuantity ?? null;
  const legacyStockUnit = (
    asText(value.stock_unit)
    || asText(value.stockUnit)
    || asText(fallback.stock_unit)
    || asText(fallback.stockUnit)
    || defaultUnit
    || '份'
  ).trim();
  const legacyExpiryDate = (asText(value.expiry_date) || asText(value.expiryDate)).trim();

  return {
    ...fallback,
    ...value,
    name: asText(value.name) || asText(fallback.name),
    type,
    category: asText(value.category) || asText(fallback.category),
    suitableMealTypes: normalizeAiDraftTagValues(
      value.suitable_meal_types ?? value.suitableMealTypes ?? fallback.suitable_meal_types ?? fallback.suitableMealTypes,
    ),
    flavorTags: normalizeAiDraftTagValues(
      value.flavor_tags ?? value.flavorTags ?? fallback.flavor_tags ?? fallback.flavorTags,
    ),
    sourceName: asText(value.source_name) || asText(value.sourceName) || asText(fallback.source_name) || asText(fallback.sourceName),
    notes: asText(value.notes) || asText(fallback.notes),
    defaultUnit,
    defaultStorage,
    defaultLowStockThreshold,
    linkedIngredientId,
    unitConversions,
    legacyStockQuantity,
    legacyStockUnit,
    legacyExpiryDate,
    favorite: Boolean(value.favorite ?? fallback.favorite),
  };
}

function isReadyLikeFoodProfileType(value: string) {
  return value === 'readyMade' || value === 'instant' || value === 'packaged';
}

function legacyStockLabel(record: ReturnType<typeof profileRecord>) {
  const quantity = draftNumberInputValue(record.legacyStockQuantity, '');
  return typeof quantity === 'number' ? formatFoodStockAmount(quantity, record.legacyStockUnit || '份') : null;
}

function thresholdLabel(value: unknown, unit: string) {
  if (value == null || value === '') return null;
  const parsed = parseOptionalFoodThreshold(String(value));
  if (parsed.error || parsed.value == null) return String(value);
  return `${parsed.value}${unit ? ` ${unit}` : ''}`;
}

function resolveIngredientName(
  ingredientId: string,
  ingredients: readonly Ingredient[] | undefined,
  ingredientOptions: readonly AiResourceOption[] | undefined,
  loadedIngredientOptions: readonly AiResourceOption[] | undefined,
  before: Record<string, unknown>,
) {
  if (!ingredientId) return '未关联';
  const matched = ingredients?.find((entry) => entry.id === ingredientId);
  if (matched?.name) return matched.name;
  const matchedOption = ingredientOptions?.find((entry) => entry.id === ingredientId);
  if (matchedOption?.label) return matchedOption.label;
  const matchedLoaded = loadedIngredientOptions?.find((entry) => entry.id === ingredientId);
  if (matchedLoaded?.label) return matchedLoaded.label;
  const beforeId = asText(before.linked_ingredient_id).trim();
  const beforeName = asText(before.linked_ingredient_name).trim();
  if (beforeId === ingredientId && beforeName) return beforeName;
  return ingredientId;
}

function formatWithBefore(currentLabel: string, beforeLabel: string | null) {
  if (beforeLabel == null || beforeLabel === currentLabel) return currentLabel;
  return `${currentLabel}（原：${beforeLabel}）`;
}

function summaryItems(
  record: ReturnType<typeof profileRecord>,
  before: Record<string, unknown>,
  options: {
    action: string;
    includeLegacyStock?: boolean;
    ingredients?: readonly Ingredient[];
    ingredientOptions?: readonly AiResourceOption[];
    loadedIngredientOptions?: readonly AiResourceOption[];
  },
) {
  const isUpdate = options.action === 'update' && Object.keys(before).length > 0;
  const legacyStock = options.includeLegacyStock ? legacyStockLabel(record) : null;
  const currentThreshold = thresholdLabel(record.defaultLowStockThreshold, record.defaultUnit);
  const beforeUnit = isUpdate && hasAnyKey(before, ['default_unit']) ? (asText(before.default_unit).trim() || '未设置') : null;
  const beforeStorage = isUpdate && hasAnyKey(before, ['default_storage']) ? (asText(before.default_storage).trim() || '未设置') : null;
  const beforeThreshold = isUpdate && hasAnyKey(before, ['default_low_stock_threshold'])
    ? (thresholdLabel(before.default_low_stock_threshold, asText(before.default_unit).trim()) ?? '未设置')
    : null;
  const beforeConversions = isUpdate && hasAnyKey(before, ['unit_conversions'])
    ? formatUnitConversions(parseUnitConversions(before.unit_conversions), asText(before.default_unit).trim())
    : null;
  const currentConversions = formatUnitConversions(record.unitConversions, record.defaultUnit);
  const showConversions = record.unitConversions.length > 0 || (beforeConversions != null && beforeConversions !== currentConversions);

  const currentLinked = resolveIngredientName(
    record.linkedIngredientId,
    options.ingredients,
    options.ingredientOptions,
    options.loadedIngredientOptions,
    before,
  );
  const beforeLinked = isUpdate && hasAnyKey(before, ['linked_ingredient_id'])
    ? resolveIngredientName(
        asText(before.linked_ingredient_id).trim(),
        options.ingredients,
        options.ingredientOptions,
        options.loadedIngredientOptions,
        before,
      )
    : null;
  const showLinked = Boolean(record.linkedIngredientId) || (beforeLinked != null && beforeLinked !== currentLinked);
  const showThreshold = Boolean(currentThreshold) || (beforeThreshold != null && beforeThreshold !== (currentThreshold ?? '未设置'));

  const defaultUnitDisplay = formatWithBefore(record.defaultUnit || '未设置', beforeUnit);
  const defaultStorageDisplay = formatWithBefore(record.defaultStorage || '未设置', beforeStorage);
  const thresholdDisplay = formatWithBefore(currentThreshold ?? '未设置', beforeThreshold);
  const conversionsDisplay = formatWithBefore(currentConversions, beforeConversions);
  const linkedDisplay = formatWithBefore(currentLinked, beforeLinked);

  const showProfileDefaults =
    isReadyLikeFoodProfileType(record.type)
    || Boolean(record.defaultUnit)
    || Boolean(record.defaultStorage)
    || showThreshold
    || showConversions
    || showLinked;

  return [
    { label: '食物名称', value: record.name || '未命名食物' },
    { label: '类型', value: FOOD_TYPE_OPTIONS.find((option) => option.value === record.type)?.label || foodTypeText(record.type) || '未设置类型' },
    { label: '分类', value: record.category || '未填写' },
    { label: '适合餐别', value: record.suitableMealTypes.map(mealTypeLabel).filter(Boolean).join('、') || '未设置餐别' },
    { label: '口味标签', value: record.flavorTags.join('、') || '未设置口味标签' },
    { label: '来源', value: record.sourceName || '未填写' },
    ...(showProfileDefaults
      ? [
          { label: '默认单位', value: defaultUnitDisplay },
          { label: '默认存放位置', value: defaultStorageDisplay },
          ...(showThreshold ? [{ label: '低库存提醒', value: thresholdDisplay }] : []),
          ...(showConversions ? [{ label: '单位换算', value: conversionsDisplay }] : []),
          ...(showLinked ? [{ label: '关联食材', value: linkedDisplay }] : []),
          ...(legacyStock ? [{ label: '历史库存记录', value: legacyStock }] : []),
        ]
      : []),
  ];
}

function actionLabel(action: string) {
  switch (action) {
    case 'create':
      return '新增';
    case 'update':
      return '修改';
    case 'set_favorite':
      return '收藏';
    default:
      return action || '新增';
  }
}

function statusTitle(status: AiApprovalRequest['status'], action: string) {
  const label = actionLabel(action);
  if (status === 'pending') return `${label}食物信息`;
  return resolveDraftStatusCopy(status, {
    approved: `${label}食物信息已确认`,
    rejected: '这份食物信息没有保存',
    expired: '这份食物信息建议已过期',
    cancelled: '这份食物信息建议已取消',
  });
}

function resolvedSummaryText(status: AiApprovalRequest['status'], action: string) {
  if (action === 'set_favorite') {
    return resolveDraftStatusCopy(status, {
      approved: '已按确认内容更新食物收藏状态。',
      rejected: '已拒绝，该食物收藏状态保持不变。',
      expired: '本次收藏调整建议已过期，食物收藏状态保持不变。',
      cancelled: '本次收藏调整建议已取消，食物收藏状态保持不变。',
    });
  }
  return resolveDraftStatusCopy(status, {
    approved: '已按确认内容保存食物信息。',
    rejected: '已拒绝，食物库未被修改。',
    expired: '本次食物信息建议已过期，食物库未被修改。',
    cancelled: '本次食物信息建议已取消，食物库未被修改。',
  });
}

function favoriteLabel(value: unknown) {
  return Boolean(value) ? '已收藏' : '未收藏';
}

function stripLegacyStockKeys(obj: Record<string, unknown>) {
  const next = { ...obj };
  for (const key of LEGACY_FOOD_STOCK_KEYS) {
    delete next[key];
  }
  return next;
}

export function AiFoodProfileDraftView(props: {
  draft: Record<string, unknown>;
  readonly: boolean;
  status: AiApprovalRequest['status'];
  categoryOptions: Array<{ value: string; label: string; description?: string }>;
  ingredients?: readonly Ingredient[];
  ingredientOptions?: readonly AiResourceOption[];
  onLoadResourceOptions?: AiResourceOptionLoader;
  onDraftChange: (next: Record<string, unknown>) => void;
}) {
  const action = asText(props.draft.action);
  const payload = action ? recordFrom(props.draft.payload) : props.draft;
  const before = recordFrom(props.draft.before);
  const record = profileRecord(payload, before);
  const currentAction = action || 'create';

  const externalThresholdText = record.defaultLowStockThreshold == null ? '' : String(record.defaultLowStockThreshold);
  const [thresholdInput, setThresholdInput] = useState(externalThresholdText);
  const [loadedIngredientOptions, setLoadedIngredientOptions] = useState<AiResourceOption[]>([]);
  const currentlyHasLegacyStock = record.legacyStockQuantity != null || Boolean(record.legacyExpiryDate);
  const [hadLegacyStockFields, setHadLegacyStockFields] = useState(currentlyHasLegacyStock);

  useEffect(() => {
    if (currentlyHasLegacyStock) {
      setHadLegacyStockFields(true);
    }
  }, [currentlyHasLegacyStock]);

  useEffect(() => {
    setThresholdInput((current) => {
      if (current === externalThresholdText) return current;
      const parsedCurrent = parseOptionalFoodThreshold(current);
      if (!parsedCurrent.error && String(parsedCurrent.value ?? '') === externalThresholdText) {
        return current;
      }
      return externalThresholdText;
    });
  }, [externalThresholdText]);

  const linkedIdsToResolve = [record.linkedIngredientId, asText(before.linked_ingredient_id).trim()].filter(Boolean);
  const hasUnresolvedLinkedIngredient = linkedIdsToResolve.some((id) => {
    if (props.ingredients?.some((entry) => entry.id === id)) return false;
    if (props.ingredientOptions?.some((entry) => entry.id === id)) return false;
    if (loadedIngredientOptions.some((entry) => entry.id === id)) return false;
    const beforeId = asText(before.linked_ingredient_id).trim();
    const beforeName = asText(before.linked_ingredient_name).trim();
    if (beforeId === id && beforeName) return false;
    return true;
  });

  useEffect(() => {
    if (!hasUnresolvedLinkedIngredient || !props.onLoadResourceOptions) return;
    let active = true;
    void props.onLoadResourceOptions('ingredient', { query: '', offset: 0, limit: 200 }).then((options) => {
      if (active && Array.isArray(options) && options.length > 0) {
        setLoadedIngredientOptions(options);
      }
    }).catch(() => undefined);
    return () => {
      active = false;
    };
  }, [hasUnresolvedLinkedIngredient, props.onLoadResourceOptions]);

  const thresholdValidation = parseOptionalFoodThreshold(thresholdInput);
  const unitConversionError = isReadyLikeFoodProfileType(record.type)
    ? validateFoodDefaultUnitAgainstConversions(record.defaultUnit, record.unitConversions)
    : null;
  const hasPendingLegacyStockFields =
    props.status === 'pending'
    && (currentlyHasLegacyStock || hadLegacyStockFields);

  const updatePayload = (patch: Record<string, unknown>) => {
    if (action) {
      const cleanedPayload = stripLegacyStockKeys({
        ...payload,
        ...(hasAnyKey(payload, ['default_unit', 'defaultUnit']) ? {} : (record.defaultUnit ? { default_unit: record.defaultUnit } : {})),
        ...(hasAnyKey(payload, ['default_storage', 'defaultStorage']) ? {} : (record.defaultStorage ? { default_storage: record.defaultStorage } : {})),
        ...patch,
      });
      props.onDraftChange({ ...props.draft, payload: cleanedPayload });
      return;
    }
    const cleanedDraft = stripLegacyStockKeys({
      ...props.draft,
      ...(hasAnyKey(props.draft, ['default_unit', 'defaultUnit']) ? {} : (record.defaultUnit ? { default_unit: record.defaultUnit } : {})),
      ...(hasAnyKey(props.draft, ['default_storage', 'defaultStorage']) ? {} : (record.defaultStorage ? { default_storage: record.defaultStorage } : {})),
      ...patch,
    });
    props.onDraftChange(cleanedDraft);
  };

  const itemsForSummary = summaryItems(record, before, {
    action: currentAction,
    includeLegacyStock: props.status !== 'pending',
    ingredients: props.ingredients,
    ingredientOptions: props.ingredientOptions,
    loadedIngredientOptions,
  });

  const renderSummaryDetails = () => (
    <>
      <dl className="ai-draft-summary-items">
        {itemsForSummary.map((item) => (
          <div key={item.label} className="ai-draft-summary-item">
            <dt>{item.label}</dt>
            <dd>{item.value}</dd>
          </div>
        ))}
      </dl>
      {record.notes ? <p className="ai-food-profile-summary-note">{record.notes}</p> : null}
    </>
  );

  const renderSummary = () => {
    const pendingSummary = action === 'set_favorite'
      ? '确认后只更新收藏状态，不修改其他食物信息。'
      : '确认后会保存食物信息，用于餐食记录、计划和推荐。';

    if (props.status !== 'pending') {
      return (
        <AiDraftResolvedSummary
          status={normalizeDraftResolvedStatus(props.status)}
          title={statusTitle(props.status, currentAction)}
          summary={resolvedSummaryText(props.status, currentAction)}
          className="ai-food-profile-summary-card"
        >
          {renderSummaryDetails()}
        </AiDraftResolvedSummary>
      );
    }

    return (
      <>
        <AiDraftSummaryCard
          title={statusTitle(props.status, currentAction)}
          items={itemsForSummary}
          className="ai-food-profile-summary-card"
        >
          {record.notes ? <p className="ai-food-profile-summary-note">{record.notes}</p> : null}
        </AiDraftSummaryCard>
        {hasPendingLegacyStockFields ? (
          <AiDraftImpactNote tone="warning" title="旧版库存字段不会写入">
            <p>
              该草稿包含旧版库存数量或到期日；确认后仅保存食物资料默认配置，实际库存请前往库存入库流程录入。
            </p>
          </AiDraftImpactNote>
        ) : null}
        <AiDraftImpactNote tone="plan" title="确认后">
          <p>{pendingSummary}</p>
        </AiDraftImpactNote>
      </>
    );
  };

  const renderProfileForm = () => (
    <>
      <AiDraftSection
        title="核心信息"
        description="确认名称、类型和分类；分类可以选择已有选项，也可以自己填写。"
        className="ai-food-profile-section"
      >
        <label className="ai-resource-field">
          <span>食物名称</span>
          <input
            className="text-input"
            value={record.name}
            disabled={props.readonly}
            onChange={(event) => updatePayload({ name: event.target.value })}
          />
        </label>
        <div className="ai-confirmation-grid">
          <ApprovalSelectField
            label="类型"
            value={record.type}
            disabled={props.readonly}
            options={FOOD_TYPE_OPTIONS}
            onChange={(type) => updatePayload({ type })}
          />
          <ApprovalComboboxField
            label="分类"
            value={record.category}
            disabled={props.readonly}
            options={props.categoryOptions}
            placeholder="选择或输入分类"
            onChange={(category) => updatePayload({ category })}
          />
        </div>
      </AiDraftSection>
      <AiDraftSection
        title="适用场景"
        description="选择适合的餐别和口味，方便以后安排餐食。"
        className="ai-food-profile-section"
      >
        <ApprovalMultiSelectField
          label="适合餐别"
          values={record.suitableMealTypes}
          disabled={props.readonly}
          options={MEAL_TYPE_OPTIONS}
          onChange={(suitableMealTypes) => updatePayload({ suitable_meal_types: suitableMealTypes })}
        />
        <AiDraftTagInput
          label="口味标签"
          values={record.flavorTags}
          disabled={props.readonly}
          placeholder="清淡、酸甜、香辣"
          className="ai-resource-field ai-tag-input-field"
          onChange={(flavorTags) => updatePayload({ flavor_tags: flavorTags })}
        />
        <div className="ai-food-profile-tag-presets" aria-label="口味标签预设">
          {FOOD_FLAVOR_PRESETS.map((tag) => (
            <button
              key={tag}
              type="button"
              className={record.flavorTags.includes(tag) ? 'is-selected' : ''}
              disabled={props.readonly}
              onClick={() => updatePayload({
                flavor_tags: record.flavorTags.includes(tag)
                  ? record.flavorTags.filter((item) => item !== tag)
                  : [...record.flavorTags, tag],
              })}
            >
              {tag}
            </button>
          ))}
        </div>
      </AiDraftSection>
      <AiDraftSection
        title="来源与备注"
        description="填写店铺、品牌等来源信息，方便以后回看。"
        className="ai-food-profile-section"
      >
        <label className="ai-resource-field">
          <span>来源</span>
          <input
            className="text-input"
            value={record.sourceName}
            disabled={props.readonly}
            placeholder="店铺、品牌或来源"
            onChange={(event) => updatePayload({ source_name: event.target.value })}
          />
        </label>
        <label className="ai-resource-field ai-confirmation-copy-field">
          <span>备注</span>
          <textarea
            className="text-input"
            rows={2}
            value={record.notes}
            disabled={props.readonly}
            placeholder="补充食用场景或偏好"
            onChange={(event) => updatePayload({ notes: event.target.value })}
          />
        </label>
        {isReadyLikeFoodProfileType(record.type) ? (
          <div className="ai-confirmation-grid ai-confirmation-grid-three">
            <label className="ai-resource-field">
              <span>默认单位</span>
              <input
                className="text-input"
                value={record.defaultUnit}
                disabled={props.readonly}
                placeholder="例如：盒、袋、瓶"
                onChange={(event) => updatePayload({ default_unit: event.target.value })}
              />
              {unitConversionError ? <p className="ai-approval-inline-error">{unitConversionError}</p> : null}
            </label>
            <label className="ai-resource-field">
              <span>默认低库存提醒</span>
              <input
                className="text-input"
                type="text"
                inputMode="decimal"
                value={thresholdInput}
                disabled={props.readonly}
                placeholder="可选，例如：0.5、2"
                onChange={(event) => {
                  const nextText = event.target.value;
                  setThresholdInput(nextText);
                  const trimmed = nextText.trim();
                  if (!trimmed) {
                    updatePayload({ default_low_stock_threshold: null });
                    return;
                  }
                  const parsed = parseOptionalFoodThreshold(trimmed);
                  updatePayload({
                    default_low_stock_threshold: parsed.error ? trimmed : parsed.value,
                  });
                }}
              />
              {thresholdValidation.error ? (
                <p className="ai-approval-inline-error">{thresholdValidation.error}</p>
              ) : null}
            </label>
            <ApprovalSelectField
              label="默认存放位置"
              value={record.defaultStorage}
              disabled={props.readonly}
              options={STORAGE_OPTIONS}
              onChange={(defaultStorage) => updatePayload({ default_storage: defaultStorage })}
            />
          </div>
        ) : null}
      </AiDraftSection>
    </>
  );

  if (props.status !== 'pending') {
    return <div className="ai-recipe-editor ai-confirmation-editor ai-food-profile-draft-editor">{renderSummary()}</div>;
  }

  if (action === 'set_favorite') {
    return (
      <div className="ai-recipe-editor ai-confirmation-editor ai-food-profile-draft-editor">
        {renderSummary()}
        <AiDraftItemCard
          title={record.name || asText(props.draft.targetId) || '食物信息'}
          summary={`当前：${favoriteLabel(before.favorite)} · 调整后：${favoriteLabel(payload.favorite)}`}
          status={actionLabel(currentAction)}
          className="ai-food-profile-favorite-card"
        >
          <p>当前：{favoriteLabel(before.favorite)}</p>
          <p>调整后：{favoriteLabel(payload.favorite)}</p>
          <ApprovalSelectField
            label="收藏状态"
            value={String(Boolean(payload.favorite))}
            disabled={props.readonly}
            options={[
              { value: 'true', label: '加入收藏' },
              { value: 'false', label: '移出收藏' },
            ]}
            onChange={(value) => props.onDraftChange({
              ...props.draft,
              payload: { ...payload, favorite: value === 'true' },
            })}
          />
        </AiDraftItemCard>
      </div>
    );
  }

  return (
    <div className="ai-recipe-editor ai-confirmation-editor ai-food-profile-draft-editor">
      {renderSummary()}
      {renderProfileForm()}
    </div>
  );
}
