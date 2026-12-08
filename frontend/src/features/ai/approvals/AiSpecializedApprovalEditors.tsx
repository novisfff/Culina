import { DatePickerField } from '../../../components/ui-kit';
import { ApprovalSelectField, type AiResourceOption } from './AiApprovalFields';
import { asDraftArray, asNumber, asText } from './aiDraftValueUtils';
import { AiDraftImpactNote } from '../draft-ui/AiDraftImpactNote';
import { AiDraftItemCard } from '../draft-ui/AiDraftItemCard';
import { AiDraftResolvedSummary } from '../draft-ui/AiDraftResolvedSummary';
import { AiDraftSection } from '../draft-ui/AiDraftSection';
import { AiDraftSummaryCard } from '../draft-ui/AiDraftSummaryCard';
import { AiDraftEntityThumb, findResourceOption } from '../draft-ui/AiDraftVisualBadge';
import { normalizeDraftResolvedStatus, resolveDraftStatusCopy } from '../draft-ui/aiDraftStatusModel';

type DraftRecord = Record<string, unknown>;

const AVAILABILITY_LEVEL_OPTIONS = [
  { value: 'sufficient', label: '充足' },
  { value: 'present_unknown', label: '有库存，数量不确定' },
  { value: 'low', label: '少量' },
  { value: 'absent', label: '没有库存' },
];

const INVENTORY_STATUS_OPTIONS = [
  { value: 'fresh', label: '新鲜' },
  { value: 'opened', label: '已开封' },
  { value: 'frozen', label: '冷冻' },
  { value: 'expiring', label: '临期' },
];

function trackingModeLabel(value: unknown) {
  return asText(value) === 'not_track_quantity' ? '只记录是否有库存' : '记录具体数量';
}

function payloadRecord(draft: DraftRecord) {
  return draft.payload && typeof draft.payload === 'object' && !Array.isArray(draft.payload)
    ? draft.payload as DraftRecord
    : {};
}

function availabilityLevelLabel(value: unknown) {
  const labels: Record<string, string> = {
    absent: '当前没有库存',
    present_unknown: '有库存，数量不确定',
    low: '少量',
    sufficient: '充足',
  };
  return labels[asText(value)] ?? '未填写';
}

function inventoryStatusLabel(value: unknown) {
  const labels: Record<string, string> = {
    fresh: '新鲜',
    opened: '已开封',
    frozen: '冷冻',
    expiring: '临期',
  };
  return labels[asText(value)] ?? '未填写';
}

function resolvedTitle(status: string, approvedTitle: string, draftTitle: string) {
  return resolveDraftStatusCopy(status, {
    approved: approvedTitle,
    rejected: `未执行的${draftTitle}`,
    expired: `已过期的${draftTitle}`,
    cancelled: `已取消的${draftTitle}`,
  });
}

function transitionOperationRecord(draft: DraftRecord): DraftRecord {
  const ops = asDraftArray(draft.operations);
  return ops[0] ?? {};
}

export function validateIngredientTrackingTransitionForSubmit(draft: DraftRecord) {
  const operation = transitionOperationRecord(draft);
  const payload = payloadRecord(operation);
  const targetMode = asText(payload.target_mode);
  if (targetMode === 'not_track_quantity') {
    const resolution = payload.presence_resolution && typeof payload.presence_resolution === 'object'
      ? payload.presence_resolution as DraftRecord
      : null;
    if (!resolution) return '切换为只记录是否有库存时，需要确认当前库存状态';
    const availability = asText(resolution.availability_level);
    if (!['absent', 'present_unknown', 'low', 'sufficient'].includes(availability)) return '请选择切换后的库存状态';
    if (availability !== 'absent' && !asText(resolution.storage_location)) return '有库存时必须填写存放位置';
    return '';
  }
  if (targetMode === 'track_quantity') {
    const resolution = payload.exact_resolution && typeof payload.exact_resolution === 'object'
      ? payload.exact_resolution as DraftRecord
      : null;
    if (!resolution) return '切换为记录具体数量时，需要确认当前实际数量';
    if (resolution.confirm_absent === true) return '';
    if (asNumber(resolution.quantity, 0) <= 0) return '当前实际数量必须大于 0，或者选择“当前没有库存”';
    if (!asText(resolution.unit)) return '当前实际数量单位不能为空';
    if (!asText(resolution.inventory_status)) return '请选择当前库存状态';
    if (!asText(resolution.purchase_date)) return '请选择当前库存采购日';
    if (!asText(resolution.storage_location)) return '当前库存存放位置不能为空';
    return '';
  }
  return '无法识别库存管理方式，请重新选择';
}

export function AiIngredientTrackingTransitionApproval({
  draft,
  readonly,
  status = 'pending',
  onChange,
}: {
  draft: DraftRecord;
  readonly: boolean;
  status?: string;
  onChange: (draft: DraftRecord) => void;
}) {
  const operation = transitionOperationRecord(draft);
  const payload = payloadRecord(operation);
  const before = operation.before && typeof operation.before === 'object' && !Array.isArray(operation.before)
    ? operation.before as DraftRecord
    : {};
  const targetMode = asText(payload.target_mode);
  const batchCount = asDraftArray(payload.observed_batches).length;
  const updatePayload = (patch: DraftRecord) => onChange({
    ...draft,
    operations: [{ ...operation, payload: { ...payload, ...patch } }],
  });
  const presence = payload.presence_resolution && typeof payload.presence_resolution === 'object'
    ? payload.presence_resolution as DraftRecord
    : {};
  const exact = payload.exact_resolution && typeof payload.exact_resolution === 'object'
    ? payload.exact_resolution as DraftRecord
    : {};
  const updatePresence = (patch: DraftRecord) => updatePayload({ presence_resolution: { ...presence, ...patch } });
  const updateExact = (patch: DraftRecord) => updatePayload({ exact_resolution: { ...exact, ...patch } });
  const absent = exact.confirm_absent === true;

  if (status !== 'pending') {
    const resolved = normalizeDraftResolvedStatus(status);
    const isApproved = resolved === 'approved';
    const resultItems = targetMode === 'not_track_quantity'
      ? [
          { label: isApproved ? '切换后库存' : '建议库存状态', value: availabilityLevelLabel(presence.availability_level) },
          { label: '库存状态', value: inventoryStatusLabel(presence.inventory_status) },
          { label: '存放位置', value: asText(presence.storage_location) || '未填写' },
          { label: '已有库存', value: `${batchCount} 条` },
        ]
      : absent
        ? [
            { label: '当前库存', value: '当前没有库存' },
            { label: '已有库存', value: `${batchCount} 条` },
          ]
        : [
            { label: '当前实际数量', value: `${asNumber(exact.quantity, 0)} ${asText(exact.unit)}`.trim() || '未填写' },
            { label: '库存状态', value: inventoryStatusLabel(exact.inventory_status) },
            { label: '存放位置', value: asText(exact.storage_location) || '未填写' },
            { label: '已有库存', value: `${batchCount} 条` },
          ];

    return (
      <section className="ai-recipe-editor ai-confirmation-editor ai-ingredient-tracking-transition" aria-label="库存管理方式切换">
        <AiDraftResolvedSummary
          status={resolved}
          title={resolvedTitle(status, '库存管理方式已切换', '库存管理方式建议')}
          summary={`${asText(before.name, '当前食材')} · ${trackingModeLabel(before.quantity_tracking_mode)} → ${trackingModeLabel(targetMode)}`}
          className="ai-ingredient-tracking-resolved-summary"
        >
          <dl className="ai-draft-summary-items">
            {resultItems.map((item) => (
              <div key={item.label} className="ai-draft-summary-item">
                <dt>{item.label}</dt>
                <dd>{item.value}</dd>
              </div>
            ))}
          </dl>
          <AiDraftImpactNote
            tone="neutral"
            title={isApproved ? '切换结果' : '未执行说明'}
            className="ai-ingredient-tracking-impact"
          >
            <p>
              {resolveDraftStatusCopy(status, {
                approved: '已按确认内容完成切换，这里保留结果供你核对。',
                rejected: '已拒绝切换，该食材原有的库存管理方式与库存记录保持不变。',
                expired: '本次切换建议已过期，该食材原有的库存管理方式与库存记录保持不变。',
                cancelled: '本次切换建议已取消，该食材原有的库存管理方式与库存记录保持不变。',
              })}
            </p>
          </AiDraftImpactNote>
        </AiDraftResolvedSummary>
      </section>
    );
  }

  return (
    <section className="ai-recipe-editor ai-confirmation-editor ai-ingredient-tracking-transition" aria-label="库存管理方式切换">
      <AiDraftSummaryCard
        title={asText(before.name, '当前食材')}
        tone="warning"
        items={[
          { label: '当前方式', value: trackingModeLabel(before.quantity_tracking_mode) },
          { label: '切换为', value: trackingModeLabel(targetMode) },
          { label: '已有库存', value: `${batchCount} 条` },
        ]}
        className="ai-ingredient-tracking-summary-card"
      >
        <p className="ai-specialized-summary-hint">
          {targetMode === 'not_track_quantity' ? '现有库存会改为只记录是否有库存' : '需要填写当前真实数量'}
        </p>
      </AiDraftSummaryCard>
      <AiDraftImpactNote tone="danger" title="切换库存管理方式的影响" className="ai-ingredient-tracking-impact">
        <p>确认后会改变这个食材的库存管理方式。</p>
        <p>
          {targetMode === 'not_track_quantity'
            ? '现有库存会改为只记录是否有库存，具体数量将不再保留。'
            : '需要依据当前真实库存重新建立具体数量状态。'}
        </p>
      </AiDraftImpactNote>

      <AiDraftSection
        title={targetMode === 'not_track_quantity' ? '切换后库存状态' : '当前真实库存'}
        description={
          targetMode === 'not_track_quantity'
            ? '确认切换后的库存状态与存放位置。'
            : '填写当前实际库存数量，或勾选当前没有库存。'
        }
      >
        {targetMode === 'not_track_quantity' ? (
          <div className="ai-confirmation-grid ai-specialized-form-grid">
            <ApprovalSelectField
              label="切换后的库存状态"
              value={asText(presence.availability_level, 'sufficient')}
              disabled={readonly}
              options={AVAILABILITY_LEVEL_OPTIONS}
              onChange={(availability) => {
                updatePresence({
                  availability_level: availability,
                  ...(availability === 'absent' ? { purchase_date: null, expiry_date: null, storage_location: null } : {}),
                });
              }}
            />
            {asText(presence.availability_level, 'sufficient') !== 'absent' ? (
              <>
                <ApprovalSelectField
                  label="库存状态"
                  value={asText(presence.inventory_status, 'fresh')}
                  disabled={readonly}
                  options={INVENTORY_STATUS_OPTIONS}
                  onChange={(inventoryStatus) => updatePresence({ inventory_status: inventoryStatus })}
                />
                <label className="ai-resource-field">
                  <span>存放位置</span>
                  <input className="text-input" value={asText(presence.storage_location)} disabled={readonly} onChange={(event) => updatePresence({ storage_location: event.target.value })} />
                </label>
                <label className="ai-resource-field">
                  <span>采购日</span>
                  <DatePickerField ariaLabel="采购日" value={asText(presence.purchase_date)} disabled={readonly} allowClear onChange={(purchaseDate) => updatePresence({ purchase_date: purchaseDate || null })} />
                </label>
                <label className="ai-resource-field">
                  <span>到期日</span>
                  <DatePickerField ariaLabel="到期日" value={asText(presence.expiry_date)} disabled={readonly} allowClear onChange={(expiryDate) => updatePresence({ expiry_date: expiryDate || null })} />
                </label>
              </>
            ) : null}
            <label className="ai-resource-field ai-specialized-full">
              <span>备注</span>
              <textarea className="text-input" rows={2} value={asText(presence.notes)} disabled={readonly} onChange={(event) => updatePresence({ notes: event.target.value })} />
            </label>
          </div>
        ) : (
          <div className="ai-confirmation-grid ai-specialized-form-grid">
            <label className="ai-specialized-checkbox ai-specialized-full">
              <input
                type="checkbox"
                checked={absent}
                disabled={readonly}
                onChange={(event) => updatePayload({
                  exact_resolution: event.target.checked
                    ? { confirm_absent: true, quantity: null, unit: null, inventory_status: null, purchase_date: null, expiry_date: null, storage_location: null, notes: '' }
                    : { ...exact, confirm_absent: false },
                })}
              />
              <span>当前没有库存</span>
            </label>
            {!absent ? (
              <>
                <label className="ai-resource-field">
                  <span>当前实际数量</span>
                  <input className="text-input" type="number" min="0" step="any" value={exact.quantity == null ? '' : String(exact.quantity)} disabled={readonly} onChange={(event) => updateExact({ quantity: event.target.value ? Number(event.target.value) : null })} />
                </label>
                <label className="ai-resource-field">
                  <span>单位</span>
                  <input className="text-input" value={asText(exact.unit)} disabled={readonly} onChange={(event) => updateExact({ unit: event.target.value })} />
                </label>
                <ApprovalSelectField
                  label="库存状态"
                  value={asText(exact.inventory_status, 'fresh')}
                  disabled={readonly}
                  options={INVENTORY_STATUS_OPTIONS}
                  onChange={(inventoryStatus) => updateExact({ inventory_status: inventoryStatus })}
                />
                <label className="ai-resource-field">
                  <span>存放位置</span>
                  <input className="text-input" value={asText(exact.storage_location)} disabled={readonly} onChange={(event) => updateExact({ storage_location: event.target.value })} />
                </label>
                <label className="ai-resource-field">
                  <span>采购日</span>
                  <DatePickerField ariaLabel="采购日" value={asText(exact.purchase_date)} disabled={readonly} required onChange={(purchaseDate) => updateExact({ purchase_date: purchaseDate || null })} />
                </label>
                <label className="ai-resource-field">
                  <span>到期日</span>
                  <DatePickerField ariaLabel="到期日" value={asText(exact.expiry_date)} disabled={readonly} allowClear onChange={(expiryDate) => updateExact({ expiry_date: expiryDate || null })} />
                </label>
                <label className="ai-resource-field ai-specialized-full">
                  <span>备注</span>
                  <textarea className="text-input" rows={2} value={asText(exact.notes)} disabled={readonly} onChange={(event) => updateExact({ notes: event.target.value })} />
                </label>
              </>
            ) : null}
          </div>
        )}
      </AiDraftSection>
      <p className="ai-specialized-boundary-copy">确认时会核对最新的食材和库存信息，避免覆盖其他人的修改。</p>
    </section>
  );
}

function mealFoods(value: unknown): DraftRecord[] {
  return asDraftArray(value).map((item): DraftRecord => ({
    ...item,
    foodId: asText(item.foodId) || asText(item.food_id),
    name: asText(item.name) || asText(item.foodName),
  }));
}

export function validateMealCompositionCorrectionForSubmit(draft: DraftRecord) {
  const payload = payloadRecord(draft);
  if (asText(payload.inventoryAdjustment) !== 'none') return '纠正餐食组成不能调整历史库存';
  const foods = mealFoods(payload.foods);
  if (foods.length === 0) return '餐食记录至少需要保留 1 项食物';
  if (foods.some((food) => !asText(food.foodId) || !asText(food.name))) return '餐食组成中的食物必须来自食物库';
  if (foods.some((food) => asNumber(food.servings, 0) <= 0)) return '每项食物的份数必须大于 0';
  return '';
}

export function AiMealCompositionCorrectionApproval({
  draft,
  readonly,
  status = 'pending',
  foodOptions,
  onChange,
}: {
  draft: DraftRecord;
  readonly: boolean;
  status?: string;
  foodOptions?: readonly AiResourceOption[];
  onChange: (draft: DraftRecord) => void;
}) {
  const payload = payloadRecord(draft);
  const before = draft.before && typeof draft.before === 'object' && !Array.isArray(draft.before) ? draft.before as DraftRecord : {};
  const beforeFoods = mealFoods(before.foods);
  const foods = mealFoods(payload.foods);
  const updateFoods = (nextFoods: DraftRecord[]) => onChange({ ...draft, payload: { ...payload, foods: nextFoods, inventoryAdjustment: 'none' } });

  if (status !== 'pending') {
    const resolved = normalizeDraftResolvedStatus(status);
    const isApproved = resolved === 'approved';
    return (
      <section className="ai-recipe-editor ai-confirmation-editor ai-meal-composition-correction" aria-label="纠正餐食组成">
        <AiDraftResolvedSummary
          status={resolved}
          title={resolvedTitle(status, '餐食组成已纠正', '餐食组成建议')}
          summary={resolveDraftStatusCopy(status, {
            approved: `已按确认纠正为 ${foods.length} 项食物`,
            rejected: `已拒绝，原记录（${beforeFoods.length} 项食物）保持不变`,
            expired: `本次建议已过期，原记录（${beforeFoods.length} 项食物）保持不变`,
            cancelled: `本次建议已取消，原记录（${beforeFoods.length} 项食物）保持不变`,
          })}
          className="ai-meal-composition-resolved-summary"
        >
          <dl className="ai-draft-summary-items">
            <div className="ai-draft-summary-item">
              <dt>原记录</dt>
              <dd>{beforeFoods.length} 项食物</dd>
            </div>
            <div className="ai-draft-summary-item">
              <dt>{isApproved ? '纠正后' : '原建议方案'}</dt>
              <dd>{foods.length} 项食物</dd>
            </div>
          </dl>
          <ul className="ai-meal-composition-resolved-list" aria-label={isApproved ? '纠正后食物' : '原建议食物'}>
            {foods.map((food, index) => (
              <li key={asText(food.entryId) || `${asText(food.foodId)}-${index}`}>
                <strong>{asText(food.name, '未命名食物')}</strong>
                <span>{asNumber(food.servings, 1)} 份{asText(food.note) ? ` · ${asText(food.note)}` : ''}</span>
              </li>
            ))}
          </ul>
          <AiDraftImpactNote tone="neutral" title="库存影响说明" className="ai-meal-composition-inventory-boundary">
            <p>不会补回、追加或重新计算历史库存，也不会改变关联餐食计划事实。</p>
          </AiDraftImpactNote>
        </AiDraftResolvedSummary>
      </section>
    );
  }

  return (
    <section className="ai-recipe-editor ai-confirmation-editor ai-meal-composition-correction" aria-label="纠正餐食组成">
      <AiDraftSummaryCard
        title="餐食组成调整概览"
        tone="plan"
        items={[
          { label: '原记录', value: `${beforeFoods.length} 项食物` },
          { label: '调整后', value: `${foods.length} 项食物` },
          { label: '历史库存', value: '不做调整' },
        ]}
        className="ai-meal-composition-summary-card"
      />
      <AiDraftSection title="原记录与纠正后对比" description="确认实际吃到的食物和份数变化。">
        <div className="ai-meal-composition-compare">
          <section className="ai-meal-composition-compare-col">
            <span className="ai-meal-composition-compare-label">原记录</span>
            {beforeFoods.length > 0 ? beforeFoods.map((food) => (
              <p key={asText(food.entryId) || asText(food.foodId)}>
                <strong>{asText(food.name)}</strong>
                <em>{asNumber(food.servings, 1)} 份</em>
              </p>
            )) : <p className="subtle">暂无食物</p>}
          </section>
          <span className="ai-meal-composition-compare-arrow" aria-hidden="true">→</span>
          <section className="ai-meal-composition-compare-col">
            <span className="ai-meal-composition-compare-label">纠正后</span>
            {foods.length > 0 ? foods.map((food) => (
              <p key={asText(food.entryId) || asText(food.foodId)}>
                <strong>{asText(food.name)}</strong>
                <em>{asNumber(food.servings, 1)} 份</em>
              </p>
            )) : <p className="subtle">暂无食物</p>}
          </section>
        </div>
      </AiDraftSection>
      <AiDraftSection title="调整后食物项" description="可调整每项食物的实际份数和备注，或移除多余条目。">
        <div className="ai-meal-composition-edit-list">
          {foods.map((food, index) => {
            const foodOption = findResourceOption(foodOptions, {
              id: asText(food.foodId),
              name: asText(food.name),
            });
            return (
              <AiDraftItemCard
                key={asText(food.entryId) || `${asText(food.foodId)}-${index}`}
                title={asText(food.name, '未命名食物')}
                summary={`${asNumber(food.servings, 1)} 份`}
                leading={(
                  <AiDraftEntityThumb
                    imageUrl={foodOption?.imageUrl}
                    category={foodOption?.description}
                    name={asText(food.name)}
                  />
                )}
                status={`食物 ${index + 1}`}
                footer={!readonly && foods.length > 1 ? (
                  <button type="button" className="ghost-button ai-draft-remove-button" onClick={() => updateFoods(foods.filter((_, itemIndex) => itemIndex !== index))}>
                    移除
                  </button>
                ) : undefined}
              >
                <div className="ai-confirmation-grid ai-specialized-form-grid">
                  <label className="ai-resource-field">
                    <span>实际份数</span>
                    <input className="text-input" type="number" min="0.1" step="0.1" value={String(food.servings ?? 1)} disabled={readonly} onChange={(event) => updateFoods(foods.map((item, itemIndex) => itemIndex === index ? { ...item, servings: Number(event.target.value) } : item))} />
                  </label>
                  <label className="ai-resource-field">
                    <span>食物备注</span>
                    <input className="text-input" value={asText(food.note)} disabled={readonly} onChange={(event) => updateFoods(foods.map((item, itemIndex) => itemIndex === index ? { ...item, note: event.target.value } : item))} />
                  </label>
                </div>
              </AiDraftItemCard>
            );
          })}
        </div>
      </AiDraftSection>
      <AiDraftImpactNote tone="warning" title="库存影响说明" className="ai-meal-composition-inventory-boundary">
        <p>不会补回、追加或重新计算历史库存，也不会改变关联餐食计划事实。</p>
      </AiDraftImpactNote>
    </section>
  );
}
