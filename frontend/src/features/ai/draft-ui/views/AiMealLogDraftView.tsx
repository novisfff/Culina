import { useContext, useMemo, useState } from 'react';
import { QueryClientContext, useQueries, useQuery } from '@tanstack/react-query';
import { api } from '../../../../api/client';
import { mediaApi } from '../../../../api/mediaApi';
import { queryKeys, scopeFamilyQueryKey } from '../../../../api/queryKeys';
import type { AiApprovalRequest, MediaAsset } from '../../../../api/types';
import { useFamilyIdScope } from '../../../../auth/AuthContext';
import { DatePickerField, StarRatingInput, StatusBadge } from '../../../../components/ui-kit';
import { resolveMediaUrl } from '../../../../lib/assets';
import {
  AiSearchableResourceSelect,
  ApprovalComboboxField,
  ApprovalSelectField,
  ResourceSelectIcon,
} from '../../approvals/AiApprovalFields';
import type { AiResourceOption, AiResourceOptionLoader } from '../../approvals/AiApprovalFields';
import {
  asDraftArray,
  asNumber,
  asText,
  draftNumberFromInput,
  draftNumberInputValue,
} from '../../approvals/aiDraftValueUtils';
import { AiDraftDisclosureRow } from '../AiDraftDisclosureRow';
import { AiDraftImpactNote } from '../AiDraftImpactNote';
import { AiDraftItemCard } from '../AiDraftItemCard';
import { AiDraftResolvedSummary } from '../AiDraftResolvedSummary';
import { AiDraftSection } from '../AiDraftSection';
import { AiDraftSummaryCard } from '../AiDraftSummaryCard';
import { AiDraftEntityThumb, AiDraftVisualBadge, findResourceOption } from '../AiDraftVisualBadge';
import { useAiConversationMediaMap } from '../AiConversationMediaContext';
import { normalizeDraftResolvedStatus, resolveDraftStatusCopy } from '../aiDraftStatusModel';
import { AI_MEAL_TYPE_OPTIONS, aiMealTypeLabel } from '../mealTypeOptions';
import { mealLogFoodsFromDraft } from '../mealLogPayloadNormalizer';
import { isRefToken, resolveRefProducerLabel, type RefProducerSummary } from './changesetApprovalModel';

const COMPACT_LIST_THRESHOLD = 3;

const MOOD_OPTIONS = [
  { value: '满足', label: '满足' },
  { value: '清淡', label: '清淡' },
  { value: '匆忙', label: '匆忙' },
  { value: '聚餐', label: '聚餐' },
  { value: '孩子喜欢', label: '孩子喜欢' },
];

const READY_LIKE_FOOD_TYPES = new Set(['readyMade', 'instant', 'packaged']);

function recordFrom(value: unknown) {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

const mealTypeLabel = aiMealTypeLabel;

function formatServingCount(value: unknown) {
  const numeric = asNumber(value, 0);
  return Number.isInteger(numeric) ? String(numeric) : String(Number(numeric.toFixed(1)));
}

function ratingInputValue(value: unknown) {
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return asText(value);
}

function ratingDisplayText(value: unknown) {
  const rating = typeof value === 'number' && Number.isFinite(value) ? value : Number(asText(value));
  if (!Number.isFinite(rating) || rating <= 0) return '未评分';
  return `${rating.toFixed(1).replace(/\.0$/, '')} 分`;
}

function countLabel(value: unknown, unit: string) {
  const count = Array.isArray(value) ? value.length : 0;
  return count > 0 ? `${count} ${unit}` : '无';
}

function mealLogPlanSyncLabel(
  record: Record<string, unknown>,
  recordAction: string,
  status: AiApprovalRequest['status'],
) {
  if (isRefToken(record.planItemId)) return '关联前置安排';
  if (asText(record.planItemId)) return '已关联';
  if (recordAction !== 'create') return '未关联';
  if (record.syncToPlan === false) return '不同步';
  if (status !== 'pending' && record.syncToPlan !== true) return '未关联';
  return '同步到当日安排';
}

function mealLogSummaryItems(
  record: Record<string, unknown>,
  recordAction: string,
  status: AiApprovalRequest['status'],
) {
  const foods = mealLogFoodsFromDraft(record.foods);
  const totalServings = foods.reduce((sum, food) => sum + asNumber(food.servings, 0), 0);
  return [
    { label: '日期', value: asText(record.date) || '未填写日期' },
    { label: '餐别', value: mealTypeLabel(record.mealType) || '未填写餐别' },
    { label: '食物', value: `${foods.length} 项` },
    { label: '总份数', value: `${formatServingCount(totalServings)} 份` },
    { label: '参与家人', value: countLabel(record.participantUserIds, '人') },
    { label: '照片', value: countLabel(record.mediaIds, '张') },
    { label: '餐食安排', value: mealLogPlanSyncLabel(record, recordAction, status) },
    { label: '心情', value: asText(record.mood) || '未填写心情' },
  ];
}

function actionLabel(action: string) {
  if (action === 'update_details') return '补充';
  if (action === 'rate_food') return '评分';
  return '新增';
}

function statusTitle(status: AiApprovalRequest['status'], action: string) {
  const label = actionLabel(action);
  if (status === 'pending') return `${label}餐食记录`;
  return resolveDraftStatusCopy(status, {
    approved: `${label}餐食记录已确认`,
    rejected: '这条餐食记录没有保存',
    expired: '这份餐食记录草稿已过期',
    cancelled: '这份餐食记录草稿已取消',
  });
}

function pendingTitle(action: string) {
  if (action === 'update_details') return '补充餐食记录';
  if (action === 'rate_food') return '更新餐食评分';
  return '待确认餐食记录';
}

function AiMealLogReferenceGridView({
  participantIds,
  mediaIds,
  participantEmptyLabel,
  mediaEmptyLabel,
  memberNameById,
  mediaById,
}: {
  participantIds: readonly string[];
  mediaIds: readonly string[];
  participantEmptyLabel: string;
  mediaEmptyLabel: string;
  memberNameById: ReadonlyMap<string, string>;
  mediaById: ReadonlyMap<string, MediaAsset>;
}) {
  const unknownCount = participantIds.filter((id) => !memberNameById.has(id)).length;
  let unknownIndex = 0;

  return (
    <div className="ai-meal-log-reference-grid">
      <div className="ai-meal-log-reference-group">
        <span>参与家人</span>
        <div className="ai-meal-log-reference-chips">
          {participantIds.length > 0
            ? participantIds.map((id) => {
                const resolvedName = memberNameById.get(id);
                if (resolvedName) {
                  return <em key={id}>{resolvedName}</em>;
                }
                unknownIndex += 1;
                const fallbackLabel = unknownCount > 1 ? `家庭成员 ${unknownIndex}` : '家庭成员';
                return <em key={id}>{fallbackLabel}</em>;
              })
            : <em className="is-empty">{participantEmptyLabel}</em>}
        </div>
      </div>
      <div className="ai-meal-log-reference-group">
        <span>照片</span>
        <div className="ai-meal-log-reference-chips">
          {mediaIds.length > 0
            ? mediaIds.map((mediaId, index) => {
                const asset = mediaById.get(mediaId);
                const thumbUrl = asset ? resolveMediaUrl(asset, 'thumb') : undefined;
                const rawAlt = asset?.alt?.trim() ?? '';
                const label = rawAlt && rawAlt !== mediaId && !/^(?:photo|media)[-_]/i.test(rawAlt)
                  ? rawAlt
                  : `照片 ${index + 1}`;
                return (
                  <em key={mediaId} className={thumbUrl ? 'ai-meal-log-media-chip' : undefined}>
                    {thumbUrl ? (
                      <img
                        className="ai-meal-log-media-chip-thumb"
                        src={thumbUrl}
                        alt={label}
                      />
                    ) : null}
                    <span>{label}</span>
                  </em>
                );
              })
            : <em className="is-empty">{mediaEmptyLabel}</em>}
        </div>
      </div>
    </div>
  );
}

function AiMealLogReferenceGridWithQueries({
  participantIds,
  mediaIds,
  participantEmptyLabel,
  mediaEmptyLabel,
  conversationMediaMap,
}: {
  participantIds: readonly string[];
  mediaIds: readonly string[];
  participantEmptyLabel: string;
  mediaEmptyLabel: string;
  conversationMediaMap: ReadonlyMap<string, MediaAsset>;
}) {
  const familyScope = useFamilyIdScope();
  const membersQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.members),
    queryFn: () => api.getMembers(),
    enabled: participantIds.length > 0,
    staleTime: 60_000,
    retry: false,
  });
  const memberNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const member of membersQuery.data ?? []) {
      const label = (member.display_name || member.username || '').trim();
      if (!label) continue;
      if (member.id) map.set(member.id, label);
    }
    return map;
  }, [membersQuery.data]);
  const missingMediaIds = useMemo(
    () => Array.from(new Set(mediaIds.filter((mediaId) => !conversationMediaMap.has(mediaId)))),
    [conversationMediaMap, mediaIds],
  );
  const mediaAccessQueries = useQueries({
    queries: missingMediaIds.map((mediaId) => ({
      queryKey: scopeFamilyQueryKey(familyScope, queryKeys.mediaAccess(mediaId)),
      queryFn: () => mediaApi.getMediaAccess(mediaId),
      staleTime: 5 * 60_000,
      retry: false,
    })),
  });
  const mergedMediaById = useMemo(() => {
    const map = new Map<string, MediaAsset>(conversationMediaMap);
    missingMediaIds.forEach((mediaId, index) => {
      const asset = mediaAccessQueries[index]?.data;
      if (asset) map.set(mediaId, asset);
    });
    return map;
  }, [conversationMediaMap, mediaAccessQueries, missingMediaIds]);

  return (
    <AiMealLogReferenceGridView
      participantIds={participantIds}
      mediaIds={mediaIds}
      participantEmptyLabel={participantEmptyLabel}
      mediaEmptyLabel={mediaEmptyLabel}
      memberNameById={memberNameById}
      mediaById={mergedMediaById}
    />
  );
}

const EMPTY_MEMBER_NAME_MAP: ReadonlyMap<string, string> = new Map();

function AiMealLogReferenceGrid({
  participantValue,
  mediaValue,
  participantEmptyLabel,
  mediaEmptyLabel,
}: {
  participantValue: unknown;
  mediaValue: unknown;
  participantEmptyLabel: string;
  mediaEmptyLabel: string;
}) {
  const queryClient = useContext(QueryClientContext);
  const conversationMediaMap = useAiConversationMediaMap();
  const participantIds = useMemo(
    () => (Array.isArray(participantValue) ? participantValue.map(String).filter(Boolean) : []),
    [participantValue],
  );
  const mediaIds = useMemo(
    () => (Array.isArray(mediaValue) ? mediaValue.map(String).filter(Boolean) : []),
    [mediaValue],
  );

  if (queryClient && (participantIds.length > 0 || mediaIds.some((id) => !conversationMediaMap.has(id)))) {
    return (
      <AiMealLogReferenceGridWithQueries
        participantIds={participantIds}
        mediaIds={mediaIds}
        participantEmptyLabel={participantEmptyLabel}
        mediaEmptyLabel={mediaEmptyLabel}
        conversationMediaMap={conversationMediaMap}
      />
    );
  }

  return (
    <AiMealLogReferenceGridView
      participantIds={participantIds}
      mediaIds={mediaIds}
      participantEmptyLabel={participantEmptyLabel}
      mediaEmptyLabel={mediaEmptyLabel}
      memberNameById={EMPTY_MEMBER_NAME_MAP}
      mediaById={conversationMediaMap}
    />
  );
}

export function AiMealLogDraftView(props: {
  draft: Record<string, unknown>;
  readonly: boolean;
  status: AiApprovalRequest['status'];
  foodOptions: readonly AiResourceOption[];
  refProducerByKey?: ReadonlyMap<string, RefProducerSummary>;
  onDraftChange: (next: Record<string, unknown>) => void;
  onLoadResourceOptions: AiResourceOptionLoader;
}) {
  const action = asText(props.draft.action, 'create');
  const before = recordFrom(props.draft.before);
  const payload = recordFrom(props.draft.payload);
  const isCreate = action === 'create';
  const createRecord = payload;
  const updateRecord = { ...before, ...payload };
  const initialCreateFoods = mealLogFoodsFromDraft(createRecord.foods);
  const [expandedFoodIndices, setExpandedFoodIndices] = useState<number[]>(() => {
    if (initialCreateFoods.length <= COMPACT_LIST_THRESHOLD) return [];
    const initial: number[] = [];
    initialCreateFoods.forEach((food, index) => {
      if (!asText(food.foodId)) initial.push(index);
    });
    return initial;
  });

  const updatePayload = (patch: Record<string, unknown>) => {
    props.onDraftChange({ ...props.draft, payload: { ...payload, ...patch } });
  };
  const updateCreateRecord = updatePayload;

  const renderSummaryNotes = (record: Record<string, unknown>) => (
    <>
      {asText(record.notes) ? <p className="ai-meal-log-summary-note">{asText(record.notes)}</p> : null}
    </>
  );

  const renderResolvedSummary = (record: Record<string, unknown>, recordAction: string) => (
    <AiDraftResolvedSummary
      status={normalizeDraftResolvedStatus(props.status)}
      title={statusTitle(props.status, recordAction)}
      summary={[asText(record.date), mealTypeLabel(record.mealType)].filter(Boolean).join(' · ') || '餐食记录'}
      className="ai-meal-log-summary-card"
    >
      <dl className="ai-draft-summary-items">
        {mealLogSummaryItems(record, recordAction, props.status).map((item) => (
          <div key={item.label} className="ai-draft-summary-item">
            <dt>{item.label}</dt>
            <dd>{item.value}</dd>
          </div>
        ))}
      </dl>
      {renderSummaryNotes(record)}
    </AiDraftResolvedSummary>
  );

  const renderPendingSummary = (record: Record<string, unknown>, recordAction: string) => (
    <>
      <AiDraftSummaryCard
        title={pendingTitle(recordAction)}
        items={mealLogSummaryItems(record, recordAction, props.status)}
        className="ai-meal-log-summary-card"
      >
        <p className="ai-meal-log-summary-context">
          {[asText(record.date), mealTypeLabel(record.mealType)].filter(Boolean).join(' · ') || '餐食记录'}
        </p>
        {renderSummaryNotes(record)}
      </AiDraftSummaryCard>
      <AiDraftImpactNote tone="plan" title="确认后">
        <p>
          {recordAction === 'update_details'
            ? '只补充这顿饭的详情，不会修改其中的食物。'
            : recordAction === 'rate_food'
              ? '会更新下方食物评分。'
              : isRefToken(record.planItemId)
                ? '会保存这条餐食记录，并自动关联前置新建的餐食安排（标为已吃）。'
                : !asText(record.planItemId) && record.syncToPlan !== false
                  ? '会保存这条餐食记录，并同步到当日餐食安排（已吃）。'
                  : '会保存这条餐食记录。'}
        </p>
      </AiDraftImpactNote>
    </>
  );

  const renderCreateEditor = () => {
    const foods = mealLogFoodsFromDraft(createRecord.foods);
    const useCompactFoods = foods.length > COMPACT_LIST_THRESHOLD;
    const expandedFoodSet = new Set(expandedFoodIndices);
    const allFoodsExpanded = useCompactFoods && foods.every((_, index) => expandedFoodSet.has(index));
    const toggleFoodExpanded = (index: number) => {
      setExpandedFoodIndices((current) => (
        current.includes(index) ? current.filter((i) => i !== index) : [...current, index]
      ));
    };
    const toggleAllFoodsExpanded = () => {
      setExpandedFoodIndices(allFoodsExpanded ? [] : foods.map((_, index) => index));
    };
    const updateFood = (index: number, patch: Record<string, unknown>) => {
      const rawFoods = asDraftArray(createRecord.foods);
      updateCreateRecord({
        foods: rawFoods.map((rawFood, foodIndex) => {
          if (foodIndex !== index) return rawFood;
          const next: Record<string, unknown> = { ...rawFood };
          for (const [key, val] of Object.entries(patch)) {
            if (val === undefined) {
              delete next[key];
            } else {
              next[key] = val;
            }
          }
          delete next.food_id;
          return next;
        }),
      });
    };
    const addFood = () => {
      const rawFoods = asDraftArray(createRecord.foods);
      const nextIndex = rawFoods.length;
      setExpandedFoodIndices((current) => (current.includes(nextIndex) ? current : [...current, nextIndex]));
      updateCreateRecord({ foods: [...rawFoods, { foodId: '', name: '', servings: 1, note: '' }] });
    };
    const removeFood = (index: number) => {
      const rawFoods = asDraftArray(createRecord.foods);
      if (rawFoods.length <= 1) return;
      setExpandedFoodIndices((current) => (
        current.filter((i) => i !== index).map((i) => (i > index ? i - 1 : i))
      ));
      updateCreateRecord({ foods: rawFoods.filter((_, foodIndex) => foodIndex !== index) });
    };

    return (
      <>
        {renderPendingSummary(createRecord, action)}
        <AiDraftSection
          title="餐食信息"
          description="确认日期、餐别和是否关联餐食安排。"
        >
          <div className="ai-confirmation-grid">
            <label className="ai-resource-field ai-resource-field-date">
              <span>日期</span>
              <DatePickerField
                ariaLabel="餐食日期"
                value={asText(createRecord.date)}
                required
                disabled={props.readonly}
                leadingIcon={<ResourceSelectIcon kind="calendar" />}
                onChange={(date) => updateCreateRecord({ date })}
              />
            </label>
            <ApprovalSelectField
              label="餐别"
              value={asText(createRecord.mealType, 'dinner')}
              disabled={props.readonly}
              options={AI_MEAL_TYPE_OPTIONS}
              icon="meal"
              onChange={(mealType) => updateCreateRecord({ mealType })}
            />
          </div>
          {isRefToken(createRecord.planItemId) ? (
            <p className="ai-approval-compare-copy">
              餐食安排：将自动关联前置新建餐食安排（确认后自动标为已吃）
            </p>
          ) : asText(createRecord.planItemId) ? (
            <p className="ai-approval-compare-copy">
              餐食安排：已关联（确认后将自动标为已吃）
            </p>
          ) : (
            <div className="ai-meal-log-plan-sync">
              <label className="ai-meal-log-plan-sync-toggle">
                <input
                  type="checkbox"
                  checked={createRecord.syncToPlan !== false}
                  disabled={props.readonly}
                  onChange={(event) => updateCreateRecord({ syncToPlan: event.target.checked })}
                />
                <span>同步加入当日餐食安排（标为已吃）</span>
              </label>
            </div>
          )}
        </AiDraftSection>
        <AiDraftSection
          title="食物项"
          description={useCompactFoods
            ? '食物条目较多，默认折叠展示摘要，未选择的食物自动展开。'
            : '每项食物都需要选择；还没有的食物请先添加到食物库。'}
          action={(useCompactFoods || !props.readonly) ? (
            <div className="ai-draft-section-actions">
              {useCompactFoods ? (
                <button
                  className="ghost-button ai-draft-expand-all-button"
                  type="button"
                  aria-pressed={allFoodsExpanded}
                  onClick={toggleAllFoodsExpanded}
                >
                  {allFoodsExpanded ? '收起全部' : '展开全部'}
                </button>
              ) : null}
              {!props.readonly ? (
                <button className="ghost-button ai-draft-add-button" type="button" onClick={addFood}>
                  添加食物
                </button>
              ) : null}
            </div>
          ) : null}
        >
          {foods.map((food, index) => {
            const isRefFood = isRefToken(food.foodId);
            const selectedFood = isRefFood
              ? null
              : (props.foodOptions.find((option) => (
                  option.id === asText(food.foodId) || option.label === asText(food.name)
                )) ?? null);
            const foodType = asText(food.foodType) || selectedFood?.foodType || '';
            const isReadyLike = READY_LIKE_FOOD_TYPES.has(foodType);
            const showStockControl = isReadyLike || food.deductStock;
            const stockUnit = asText(food.stockUnit) || selectedFood?.unit || '';
            const stockCurrentQuantity = asText(food.stockCurrentQuantity)
              || (selectedFood?.stockQuantity !== null && selectedFood?.stockQuantity !== undefined
                ? String(selectedFood.stockQuantity)
                : '');
            const hasKnownStock = Boolean(stockUnit && stockCurrentQuantity);
            const currentStock = hasKnownStock ? Number(stockCurrentQuantity) : Number.NaN;
            const requestedStock = Number(food.stockQuantity);
            const afterStock = hasKnownStock && Number.isFinite(currentStock) && Number.isFinite(requestedStock)
              ? String(Number(Math.max(0, currentStock - requestedStock).toFixed(2)))
              : '';
            const needsAttention = !asText(food.foodId);
            const refFoodLabel = isRefFood
              ? resolveRefProducerLabel(food.foodId, props.refProducerByKey, '前置新建食物')
              : '';
            const foodTitle = asText(food.name) || selectedFood?.label || (isRefFood ? refFoodLabel : `食物 ${index + 1}`);
            const servingsText = `${formatServingCount(food.servings)} 份`;
            const footer = !props.readonly && foods.length > 1 ? (
              <button className="ghost-button ai-draft-remove-button" type="button" onClick={() => removeFood(index)}>
                移除食物
              </button>
            ) : undefined;
            const foodDesc = isRefFood
              ? '将自动关联前置新建食物'
              : (selectedFood?.description || (asText(food.foodId) ? '已选择食物' : '请选择食物'));
            const body = (
              <>
                <div className="ai-meal-log-food-top">
                  {isRefFood ? (
                    <div className="ai-resource-field">
                      <span>食物</span>
                      <p className="ai-approval-compare-copy">
                        {asText(food.name) || (refFoodLabel && refFoodLabel !== '前置新建食物' ? refFoodLabel : '')
                          ? `${asText(food.name) || refFoodLabel}（将自动关联前置新建食物）`
                          : '将自动关联前置新建食物'}
                      </p>
                    </div>
                  ) : (
                    <AiSearchableResourceSelect
                      kind="food"
                      label="食物"
                      value={asText(food.foodId)}
                      selectedLabel={asText(food.name) || selectedFood?.label || ''}
                      placeholder="选择食物"
                      disabled={props.readonly}
                      selectedOption={selectedFood}
                      loadOptions={props.onLoadResourceOptions}
                      onSelect={(option) => updateFood(index, {
                        foodId: option.id,
                        name: option.label,
                        foodType: option.foodType || '',
                        deductStock: false,
                        stockQuantity: undefined,
                        stockUnit: option.unit || undefined,
                        stockCurrentQuantity: option.stockQuantity !== null && option.stockQuantity !== undefined
                          ? String(option.stockQuantity)
                          : undefined,
                        stockAfterQuantity: undefined,
                        stockDefaultUnit: undefined,
                        stockConversionRatio: undefined,
                      })}
                    />
                  )}
                  <label className="ai-resource-field">
                    <span>份数</span>
                    <input
                      className="text-input"
                      type="number"
                      min={0.1}
                      step={0.1}
                      value={draftNumberInputValue(food.servings, 1)}
                      disabled={props.readonly}
                      onChange={(event) => updateFood(index, { servings: draftNumberFromInput(event.target.value) })}
                    />
                  </label>
                </div>
                <label className="ai-resource-field ai-confirmation-copy-field">
                  <span>食物备注</span>
                  <textarea
                    className="text-input"
                    rows={1}
                    value={asText(food.note)}
                    disabled={props.readonly}
                    placeholder="这份食物的补充说明（可选）"
                    onChange={(event) => updateFood(index, { note: event.target.value })}
                  />
                </label>
                {showStockControl ? (
                  <AiDraftImpactNote tone="warning" title="库存扣减说明" className="ai-meal-log-stock-control">
                    <div className="ai-meal-log-stock-header">
                      <label className="ai-meal-log-stock-toggle">
                        <input
                          type="checkbox"
                          checked={food.deductStock}
                          disabled={props.readonly || (!isRefFood && !food.deductStock && (!hasKnownStock || !Number.isFinite(currentStock) || currentStock <= 0))}
                          onChange={(event) => {
                            const enabled = event.target.checked;
                            const defaultQuantity = food.stockQuantity.trim() || String(food.servings || 1);
                            updateFood(index, {
                              deductStock: enabled,
                              stockQuantity: enabled ? defaultQuantity : undefined,
                              ...(stockUnit ? { stockUnit } : {}),
                              ...(enabled && hasKnownStock && Number.isFinite(currentStock)
                                ? { stockAfterQuantity: String(Number(Math.max(0, currentStock - Number(defaultQuantity)).toFixed(2))) }
                                : { stockAfterQuantity: undefined }),
                            });
                          }}
                        />
                        <span>同时扣减库存</span>
                      </label>
                      <span className="ai-meal-log-stock-current">
                        {hasKnownStock
                          ? `当前库存 ${stockCurrentQuantity} ${stockUnit}`
                          : (isRefFood || food.deductStock
                              ? '将按前置入库后的库存扣减'
                              : '这份食物还没有可扣减的库存')}
                      </span>
                    </div>
                    {food.deductStock ? (
                      <div className="ai-meal-log-stock-fields">
                        <label className="ai-resource-field">
                          <span>扣减数量</span>
                          <input
                            className="text-input"
                            type="number"
                            min={0.1}
                            max={hasKnownStock && Number.isFinite(currentStock) ? currentStock : undefined}
                            step={0.1}
                            value={food.stockQuantity}
                            disabled={props.readonly}
                            onChange={(event) => {
                              const stockQuantity = event.target.value;
                              updateFood(index, {
                                stockQuantity,
                                ...(stockUnit ? { stockUnit } : {}),
                              });
                            }}
                          />
                        </label>
                        <div className="ai-meal-log-stock-unit">
                          <span>库存单位</span>
                          <strong>{stockUnit || '份'}</strong>
                        </div>
                        <p className="ai-meal-log-stock-footer">
                          {afterStock || food.stockAfterQuantity ? (
                            <>
                              确认后预计剩余 <strong>{afterStock || food.stockAfterQuantity} {stockUnit}</strong>
                            </>
                          ) : (
                            <>
                              确认后将按 <strong>{food.stockQuantity || String(food.servings || 1)} {stockUnit || '份'}</strong> 扣减前置入库库存
                            </>
                          )}
                        </p>
                      </div>
                    ) : null}
                  </AiDraftImpactNote>
                ) : null}
              </>
            );

            const foodOption = selectedFood ?? findResourceOption(props.foodOptions, {
              id: asText(food.foodId),
              name: foodTitle,
            });
            const foodLeading = needsAttention
              ? <AiDraftVisualBadge icon="missing" tone="warning" />
              : <AiDraftEntityThumb imageUrl={foodOption?.imageUrl} category={foodOption?.description} name={foodTitle} />;

            if (useCompactFoods) {
              return (
                <AiDraftDisclosureRow
                  key={`food-${index}`}
                  title={foodTitle}
                  summary={[servingsText, asText(food.note)].filter(Boolean).join(' · ')}
                  leading={foodLeading}
                  tone={needsAttention ? 'warning' : 'neutral'}
                  badge={(
                    <StatusBadge size="compact" tone={needsAttention ? 'warning' : 'plan'}>
                      {needsAttention ? '待选择' : servingsText}
                    </StatusBadge>
                  )}
                  expanded={expandedFoodSet.has(index)}
                  onToggle={() => toggleFoodExpanded(index)}
                  footer={footer}
                  className="ai-meal-log-food-item"
                >
                  {body}
                </AiDraftDisclosureRow>
              );
            }

            return (
              <AiDraftItemCard
                key={`${asText(food.name)}-${index}`}
                title={foodTitle}
                summary={`食物 ${index + 1} · ${foodDesc}`}
                leading={foodLeading}
                status={servingsText}
                className="ai-meal-log-food-item"
                footer={footer}
              >
                {body}
              </AiDraftItemCard>
            );
          })}
        </AiDraftSection>
        <AiDraftSection
          title="参与家人和照片"
          description="确认前先核对成员和照片。"
        >
          <AiMealLogReferenceGrid
            participantValue={createRecord.participantUserIds}
            mediaValue={createRecord.mediaIds}
            participantEmptyLabel="未选择参与家人"
            mediaEmptyLabel="未添加照片"
          />
        </AiDraftSection>
        <AiDraftSection
          title="备注与心情"
          description="补充这餐的感受和备注。"
        >
          <ApprovalComboboxField
            label="心情"
            value={asText(createRecord.mood)}
            disabled={props.readonly}
            options={MOOD_OPTIONS}
            placeholder="选择或输入心情"
            onChange={(mood) => updateCreateRecord({ mood })}
          />
          <label className="ai-resource-field ai-confirmation-copy-field">
            <span>餐食备注</span>
            <textarea
              className="text-input"
              rows={2}
              value={asText(createRecord.notes)}
              disabled={props.readonly}
              placeholder="记录这一餐的整体情况"
              onChange={(event) => updateCreateRecord({ notes: event.target.value })}
            />
          </label>
        </AiDraftSection>
      </>
    );
  };

  const renderUpdateDetailsEditor = () => (
    <>
      {renderPendingSummary(updateRecord, action)}
      <AiDraftSection
          title="参与家人和照片"
        description="确认前先核对成员和照片。"
      >
        <AiMealLogReferenceGrid
          participantValue={payload.participantUserIds}
          mediaValue={payload.mediaIds}
          participantEmptyLabel="保持不变"
          mediaEmptyLabel="保持不变"
        />
      </AiDraftSection>
      <AiDraftSection
        title="备注与心情"
        description="只补充餐食记录细节，不修改食物项。"
      >
        <ApprovalComboboxField
          label="心情"
          value={asText(payload.mood)}
          disabled={props.readonly}
          options={MOOD_OPTIONS}
          placeholder="选择或输入心情"
          onChange={(mood) => updatePayload({ mood })}
        />
        <label className="ai-resource-field ai-confirmation-copy-field">
          <span>备注</span>
          <textarea
            className="text-input"
            rows={3}
            value={asText(payload.notes)}
            disabled={props.readonly}
            placeholder="补充这一餐的说明"
            onChange={(event) => updatePayload({ notes: event.target.value })}
          />
        </label>
      </AiDraftSection>
    </>
  );

  const renderRatingEditor = () => {
    const foodRatings = asDraftArray(payload.foodEntryRatings);
    return (
      <>
        {renderPendingSummary(updateRecord, action)}
        <AiDraftSection
          title="食物评分"
          description="逐项确认本次评分变化。"
        >
          {foodRatings.map((item, index) => {
            const food = asDraftArray(before.foods).find((entry) => asText(entry.id) === asText(item.id));
            const foodLabel = asText(food?.foodName) || `食物 ${index + 1}`;
            return (
              <AiDraftItemCard
                key={`${asText(item.id)}-${index}`}
                title={foodLabel}
                summary={`当前评分 ${ratingDisplayText(food?.rating)} · 新评分 ${ratingDisplayText(item.rating)}`}
                status="评分"
                className="ai-meal-log-rating-card"
              >
                <p className="ai-approval-compare-copy">
                  {foodLabel} · 当前评分 {ratingDisplayText(food?.rating)} · 新评分 {ratingDisplayText(item.rating)}
                </p>
                <div className="ai-resource-field ai-rating-field">
                  <span>新评分</span>
                  <StarRatingInput
                    value={ratingInputValue(item.rating)}
                    disabled={props.readonly}
                    onChange={(value) => updatePayload({
                      foodEntryRatings: foodRatings.map((ratingItem, ratingIndex) => (
                        ratingIndex === index
                          ? { ...ratingItem, rating: Number(value) || null }
                          : ratingItem
                      )),
                    })}
                  />
                </div>
              </AiDraftItemCard>
            );
          })}
        </AiDraftSection>
      </>
    );
  };

  if (props.status !== 'pending') {
    const record = isCreate ? createRecord : updateRecord;
    return (
      <div className="ai-recipe-editor ai-confirmation-editor ai-meal-log-draft-editor">
        {renderResolvedSummary(record, isCreate ? 'create' : action)}
      </div>
    );
  }

  return (
    <div className="ai-recipe-editor ai-confirmation-editor ai-meal-log-draft-editor">
      {isCreate
        ? renderCreateEditor()
        : action === 'update_details'
          ? renderUpdateDetailsEditor()
          : action === 'rate_food'
            ? renderRatingEditor()
            : renderPendingSummary(updateRecord, action)}
    </div>
  );
}
