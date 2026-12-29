import { useState } from 'react';
import type { AiApprovalRequest } from '../../../../api/types';
import { DatePickerField, StatusBadge } from '../../../../components/ui-kit';
import { ApprovalSelectField, ResourceSelectIcon, type AiResourceOption } from '../../approvals/AiApprovalFields';
import { asDraftArray, asNumber, asText, draftNumberInputValue } from '../../approvals/aiDraftValueUtils';
import { AiDraftImpactNote } from '../AiDraftImpactNote';
import { AiDraftItemCard } from '../AiDraftItemCard';
import { AiDraftResolvedSummary } from '../AiDraftResolvedSummary';
import { AiDraftSection } from '../AiDraftSection';
import { AiDraftSummaryCard } from '../AiDraftSummaryCard';
import { AiDraftEntityThumb, findResourceOption } from '../AiDraftVisualBadge';
import { normalizeDraftResolvedStatus, resolveDraftStatusCopy } from '../aiDraftStatusModel';

import { AI_MEAL_TYPE_OPTIONS, aiMealTypeLabel } from '../mealTypeOptions';

type RecipeCookSchemaVersion = 'recipe_cook_operation.v2' | 'unknown';

function recordFrom(value: unknown) {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

const mealTypeLabel = aiMealTypeLabel;

function mealPlanStatusLabel(value: unknown) {
  switch (asText(value, 'planned')) {
    case 'planned':
      return '计划中';
    case 'cooked':
      return '已完成';
    case 'skipped':
      return '已跳过';
    default:
      return asText(value);
  }
}

function formatServingCount(value: unknown) {
  const numeric = asNumber(value, 0);
  return Number.isInteger(numeric) ? String(numeric) : String(Number(numeric.toFixed(1)));
}

function formatDraftQuantity(quantity: unknown, unit: unknown) {
  const numeric = asNumber(quantity, 0);
  const display = Number.isInteger(numeric) ? String(numeric) : String(Number(numeric.toFixed(2)));
  return `${display}${asText(unit) ? ` ${asText(unit)}` : ''}`;
}

function linkedPlanItemFromDraft(draft: Record<string, unknown>) {
  const before = recordFrom(draft.before);
  const linkedPlanItem = before.linkedPlanItem;
  return typeof linkedPlanItem === 'object' && linkedPlanItem !== null && !Array.isArray(linkedPlanItem)
    ? linkedPlanItem as Record<string, unknown>
    : undefined;
}

function recipeCookLinkedPlanSummary(value: Record<string, unknown> | undefined) {
  if (!value) return '未关联计划';
  const date = asText(value.plan_date) || asText(value.date);
  const meal = mealTypeLabel(value.meal_type ?? value.mealType);
  const food = asText(value.food_name) || asText(value.title) || asText(value.name);
  const status = asText(value.status) ? mealPlanStatusLabel(value.status) : '';
  return [date, meal, food, status].filter(Boolean).join(' · ') || '已关联计划';
}

function recipeCookMealLogSummary(schemaVersion: RecipeCookSchemaVersion) {
  return schemaVersion === 'recipe_cook_operation.v2' ? '完成后会记录这餐' : '这份做菜建议需要刷新后重新确认';
}

function isPartialDeductedShortage(
  shortage: Record<string, unknown>,
  allowPartial: boolean,
  previewDeductedIngredientIds: Set<string>,
) {
  if (!allowPartial) return false;
  const ingredientId = asText(shortage.ingredient_id).trim();
  if (ingredientId && previewDeductedIngredientIds.has(ingredientId)) {
    return true;
  }
  return Boolean(ingredientId)
    && asText(shortage.shortage_type) !== 'presence'
    && asNumber(shortage.available_quantity, 0) > 0;
}

function isPresenceOnlyPreviewItem(item: Record<string, unknown>) {
  return asText(item.quantity_tracking_mode) === 'not_track_quantity';
}

function recipeCookSummaryItems(
  draft: Record<string, unknown>,
  deductiblePreviewItems: Record<string, unknown>[],
  presenceOnlyPreviewItems: Record<string, unknown>[],
  shortages: Record<string, unknown>[],
  linkedPlanItem: Record<string, unknown> | undefined,
  schemaVersion: RecipeCookSchemaVersion,
  partialDeductedCount: number,
  skippedOnlyCount: number,
) {
  const mealType = asText(draft.mealType, 'dinner');
  const allowPartial = draft.allowPartialInventoryDeduction === true;
  const shortageSummary = (() => {
    if (shortages.length === 0) return '库存充足';
    if (!allowPartial) return `还缺 ${shortages.length} 项`;
    if (partialDeductedCount > 0 && skippedOnlyCount > 0) {
      return `先扣现有 ${partialDeductedCount} 项 · 跳过 ${skippedOnlyCount} 项`;
    }
    if (partialDeductedCount > 0) {
      return `${partialDeductedCount} 项先扣现有库存`;
    }
    return `跳过 ${shortages.length} 项缺料`;
  })();
  const deductionSummary = deductiblePreviewItems.length > 0
    ? `${deductiblePreviewItems.length} 种食材`
    : '没有需要扣减的库存';
  return [
    { label: '菜谱', value: asText(draft.title) || '菜谱' },
    { label: '日期', value: asText(draft.date) || '未填写日期' },
    { label: '餐别', value: aiMealTypeLabel(mealType) || mealType },
    { label: '份数', value: `${formatServingCount(draft.servings)} 份` },
    { label: '库存扣减', value: deductionSummary },
    ...(presenceOnlyPreviewItems.length > 0
      ? [{ label: '仅记有无', value: `${presenceOnlyPreviewItems.length} 种（不扣减）` }]
      : []),
    { label: '餐食记录', value: recipeCookMealLogSummary(schemaVersion) },
    { label: '关联计划', value: recipeCookLinkedPlanSummary(linkedPlanItem) },
    { label: '缺少食材', value: shortageSummary },
  ];
}

function resolvedTitle(status: string) {
  return resolveDraftStatusCopy(status, {
    approved: '做菜安排已确认',
    rejected: '做菜安排未保存',
    expired: '做菜建议已过期',
    cancelled: '做菜建议已取消',
  });
}

export function AiRecipeCookDraftView(props: {
  draft: Record<string, unknown>;
  readonly: boolean;
  status: AiApprovalRequest['status'];
  schemaVersion: RecipeCookSchemaVersion;
  requiresRegeneration: boolean;
  ingredientOptions?: readonly AiResourceOption[];
  onDraftChange: (next: Record<string, unknown>) => void;
}) {
  const previewItems = asDraftArray(props.draft.previewItems);
  const deductiblePreviewItems = previewItems.filter((item) => !isPresenceOnlyPreviewItem(item));
  const presenceOnlyPreviewItems = previewItems.filter((item) => isPresenceOnlyPreviewItem(item));
  const shortages = asDraftArray(props.draft.shortages);
  const allowPartial = props.draft.allowPartialInventoryDeduction === true;
  const previewDeductedIngredientIds = new Set(
    deductiblePreviewItems
      .filter((item) => asDraftArray(item.batches).length > 0)
      .map((item) => asText(item.ingredient_id).trim())
      .filter(Boolean),
  );
  const partialDeductedCount = shortages.filter((item) =>
    isPartialDeductedShortage(item, allowPartial, previewDeductedIngredientIds),
  ).length;
  const skippedOnlyCount = shortages.length - partialDeductedCount;
  const linkedPlanItem = linkedPlanItemFromDraft(props.draft);
  const summaryItems = recipeCookSummaryItems(
    props.draft,
    deductiblePreviewItems,
    presenceOnlyPreviewItems,
    shortages,
    linkedPlanItem,
    props.schemaVersion,
    partialDeductedCount,
    skippedOnlyCount,
  );
  const mealLogCopy = recipeCookMealLogSummary(props.schemaVersion);
  const executionCopy = props.schemaVersion === 'recipe_cook_operation.v2'
    ? (allowPartial && shortages.length > 0
      ? (partialDeductedCount > 0
        ? '确认后会按下方预览扣减现有可用库存（缺少部分跳过不补扣），并同时保存餐食记录。'
        : '确认后将跳过缺少食材，仅扣减其余可用库存，并同时保存餐食记录。')
      : '确认后会按预览扣减库存，并同时保存餐食记录。')
    : '这份做菜建议需要刷新后重新确认；当前不会扣减库存或保存餐食记录。';
  const hasSupplementalNotes = Boolean(
    asText(props.draft.notes).trim()
    || asText(props.draft.resultNote).trim()
    || asText(props.draft.adjustments).trim(),
  );
  const [notesExpanded, setNotesExpanded] = useState(hasSupplementalNotes);
  const updateDraft = (patch: Record<string, unknown>) => props.onDraftChange({ ...props.draft, ...patch });

  if (props.status !== 'pending') {
    return (
      <div className="ai-recipe-editor ai-confirmation-editor ai-recipe-cook-draft-editor">
        <AiDraftResolvedSummary
          status={normalizeDraftResolvedStatus(props.status)}
          title={resolvedTitle(props.status)}
          summary={asText(props.draft.title) || '菜谱'}
          className="ai-recipe-cook-summary-card"
        >
          <dl className="ai-draft-summary-items">
            {summaryItems.map((item) => (
              <div key={item.label} className="ai-draft-summary-item">
                <dt>{item.label}</dt>
                <dd>{item.value}</dd>
              </div>
            ))}
          </dl>
          {asText(props.draft.resultNote) ? <p className="ai-recipe-summary-note">{asText(props.draft.resultNote)}</p> : null}
        </AiDraftResolvedSummary>
      </div>
    );
  }

  return (
    <div className="ai-recipe-editor ai-confirmation-editor ai-recipe-cook-draft-editor">
      <AiDraftSummaryCard
        title={asText(props.draft.title) || '待确认做菜'}
        items={summaryItems}
        tone={props.requiresRegeneration ? 'danger' : shortages.length > 0 ? 'warning' : 'plan'}
        className="ai-recipe-cook-summary-card"
      />
      <AiDraftImpactNote tone="plan" title="确认后">
        {executionCopy}
      </AiDraftImpactNote>
      {props.requiresRegeneration ? (
        <AiDraftImpactNote tone="danger" title="需要刷新后重新确认">
          这份做菜建议已过期，请刷新后重新生成，才能确认并记录这餐。
        </AiDraftImpactNote>
      ) : null}

      <AiDraftSection
        title="做菜结果"
        description="确认本次做菜设置，并按需补充餐食记录备注。"
      >
        <div className="ai-recipe-draft-section ai-recipe-cook-subblock">
          <div className="ai-recipe-cook-subblock-eyebrow">
            <strong>做菜设置</strong>
            <span>份数、日期与餐别</span>
          </div>
          <div className="ai-confirmation-grid ai-confirmation-grid-three">
            <label className="ai-resource-field">
              <span>份数</span>
              <input className="text-input" type="number" min={0.1} step={0.1} value={draftNumberInputValue(props.draft.servings, 1)} disabled />
            </label>
            <label className="ai-resource-field ai-resource-field-date">
              <span>日期</span>
              <DatePickerField
                ariaLabel="做菜日期"
                value={asText(props.draft.date)}
                required
                disabled={props.readonly || props.requiresRegeneration}
                leadingIcon={<ResourceSelectIcon kind="calendar" />}
                onChange={(date) => updateDraft({ date })}
              />
            </label>
            <ApprovalSelectField
              label="餐别"
              value={asText(props.draft.mealType, 'dinner')}
              disabled={props.readonly || props.requiresRegeneration}
              options={AI_MEAL_TYPE_OPTIONS}
              icon="meal"
              onChange={(mealType) => updateDraft({ mealType })}
            />
          </div>
          <p className="ai-recipe-cook-inline-hint">
            份数会改变库存扣减预览，如需调整请重新生成做菜安排；{mealLogCopy}。
          </p>
          <AiDraftImpactNote tone="neutral" title="关联计划" hideTitle>
            <p>关联计划：{recipeCookLinkedPlanSummary(linkedPlanItem)}</p>
          </AiDraftImpactNote>
        </div>

        <div className="ai-recipe-draft-section ai-recipe-cook-subblock">
          <div className="ai-recipe-draft-section-head ai-recipe-draft-section-head-row">
            <div>
              <strong>餐食记录补充</strong>
              <span>
                {props.schemaVersion === 'recipe_cook_operation.v2'
                  ? '完成后会自动保存餐食记录；可按需补充备注与口味调整。'
                  : '这份做菜建议需要刷新后重新确认，当前不会保存餐食记录。'}
              </span>
            </div>
            <button
              type="button"
              className="ghost-button ai-draft-section-collapse-toggle"
              aria-expanded={notesExpanded}
              onClick={() => setNotesExpanded((current) => !current)}
            >
              <span>{notesExpanded ? '收起' : '补充备注'}</span>
              <svg
                className={`ai-draft-disclosure-chevron${notesExpanded ? ' is-expanded' : ''}`}
                viewBox="0 0 24 24"
                width="14"
                height="14"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <polyline points="6 9 12 15 18 9" />
              </svg>
            </button>
          </div>
          {notesExpanded ? (
            <div className="ai-recipe-cook-notes-grid">
              <label className="ai-resource-field ai-confirmation-copy-field">
                <span>餐食备注</span>
                <textarea className="text-input" rows={2} value={asText(props.draft.notes)} disabled={props.readonly || props.requiresRegeneration} placeholder="生成餐食记录时附带说明" onChange={(event) => updateDraft({ notes: event.target.value })} />
              </label>
              <label className="ai-resource-field ai-confirmation-copy-field">
                <span>结果备注</span>
                <textarea className="text-input" rows={2} value={asText(props.draft.resultNote)} disabled={props.readonly || props.requiresRegeneration} placeholder="记录成品效果、口味等" onChange={(event) => updateDraft({ resultNote: event.target.value })} />
              </label>
              <label className="ai-resource-field ai-confirmation-copy-field">
                <span>调整说明</span>
                <textarea className="text-input" rows={2} value={asText(props.draft.adjustments)} disabled={props.readonly || props.requiresRegeneration} placeholder="记录替换食材或临时调整" onChange={(event) => updateDraft({ adjustments: event.target.value })} />
              </label>
            </div>
          ) : null}
        </div>
      </AiDraftSection>

      <AiDraftSection
        title="食材与库存"
        description="按食材核对库存扣减预览和缺少食材提醒。"
      >
        {shortages.length > 0 ? (
          <div className="ai-recipe-draft-section ai-recipe-cook-subblock">
            <div className="ai-recipe-draft-section-head ai-recipe-draft-section-head-row">
              <div>
                <strong>缺少食材提醒</strong>
                <span>
                  {allowPartial
                    ? (partialDeductedCount > 0
                      ? '现有库存不足的食材将先扣减现有库存，其余 0 库存或缺失项将跳过不扣减。'
                      : '以下缺少食材本次将跳过不扣减，仅扣减其余可用库存。')
                    : '缺少食材时不能直接扣减库存。'}
                </span>
              </div>
              <StatusBadge size="compact" tone="warning">{`${shortages.length} 项缺料`}</StatusBadge>
            </div>
            <AiDraftImpactNote
              tone="warning"
              title={allowPartial ? (partialDeductedCount > 0 ? '部分扣减与跳过说明' : '将跳过缺料项') : '库存提醒'}
            >
              {allowPartial
                ? (partialDeductedCount > 0 && skippedOnlyCount > 0
                  ? `确认后将按现有库存扣减 ${partialDeductedCount} 项不足食材（缺少部分跳过），并跳过 ${skippedOnlyCount} 项 0 库存/缺失食材（不扣减其库存），其余可用食材按下方预览扣减，并照常保存餐食记录。`
                  : partialDeductedCount > 0
                    ? `确认后将对这 ${partialDeductedCount} 项不足食材扣减现有可用库存（缺少部分跳过不补扣），其余可用食材按下方预览扣减，并照常保存餐食记录。`
                    : `确认后将跳过这 ${shortages.length} 项缺少食材（不扣减其库存），其余可用食材按下方预览扣减，并照常保存餐食记录。`)
                : '当前安排还不能确认。请先补齐库存或调整份数，再重新生成做菜安排。'}
            </AiDraftImpactNote>
            {shortages.map((item, index) => {
              const shortageOption = findResourceOption(props.ingredientOptions, {
                id: asText(item.ingredient_id),
                name: asText(item.ingredient_name),
              });
              const partialDeducted = isPartialDeductedShortage(item, allowPartial, previewDeductedIngredientIds);
              const isPresenceShortage = asText(item.shortage_type) === 'presence';
              return (
                <AiDraftItemCard
                  key={`${asText(item.ingredient_name)}-${index}`}
                  title={asText(item.ingredient_name) || `缺少食材 ${index + 1}`}
                  summary={
                    isPresenceShortage
                      ? '家里暂无可用库存 · 仅记有无（不会扣减）'
                      : `缺 ${formatDraftQuantity(item.missing_quantity, item.unit)} · 现有 ${formatDraftQuantity(item.available_quantity, item.unit)} · 需要 ${formatDraftQuantity(item.required_quantity, item.unit)}`
                  }
                  leading={(
                    <AiDraftEntityThumb
                      imageUrl={shortageOption?.imageUrl}
                      category={shortageOption?.description}
                      name={asText(item.ingredient_name)}
                      tone="warning"
                    />
                  )}
                  tone="warning"
                  className="ai-recipe-cook-shortage-card"
                >
                  <p className="ai-recipe-cook-batch-copy">
                    {partialDeducted
                      ? '本次做菜将先扣减现有可用库存，缺少部分跳过不补扣。'
                      : allowPartial
                        ? '本次做菜将跳过该项，不扣减库存。'
                        : '请补齐库存或重新生成做菜安排。'}
                  </p>
                </AiDraftItemCard>
              );
            })}
          </div>
        ) : null}

        <div className="ai-recipe-draft-section ai-recipe-cook-subblock">
          <div className="ai-recipe-draft-section-head ai-recipe-draft-section-head-row">
            <div>
              <strong>库存扣减预览</strong>
              <span>按食材核对所需数量和将扣减的库存。</span>
            </div>
            <StatusBadge size="compact" tone="neutral">{`${deductiblePreviewItems.length} 项`}</StatusBadge>
          </div>
          {deductiblePreviewItems.length > 0 ? (
            <div className="ai-recipe-cook-preview-list">
              {deductiblePreviewItems.map((item, index) => {
                const batches = asDraftArray(item.batches);
                const ingredientOption = findResourceOption(props.ingredientOptions, {
                  id: asText(item.ingredient_id),
                  name: asText(item.ingredient_name),
                });
                return (
                  <AiDraftItemCard
                    key={`${asText(item.ingredient_name)}-${index}`}
                    title={asText(item.ingredient_name) || `食材 ${index + 1}`}
                    leading={(
                      <AiDraftEntityThumb
                        imageUrl={ingredientOption?.imageUrl}
                        category={ingredientOption?.description}
                        name={asText(item.ingredient_name)}
                      />
                    )}
                    status={`需要 ${formatDraftQuantity(item.requested_quantity, item.unit)}`}
                    className="ai-recipe-cook-preview-card"
                  >
                    <div className="ai-recipe-cook-batch-list">
                      {batches.length > 0 ? (
                        <>
                          {batches.map((batch, batchIndex) => (
                            <p className="ai-recipe-cook-batch-copy" key={`${asText(batch.inventory_item_id)}-${batchIndex}`}>
                              库存明细 {batchIndex + 1}：扣减 {formatDraftQuantity(batch.quantity, batch.unit)}
                              {asText(batch.storage_location) ? ` · ${asText(batch.storage_location)}` : ''}
                              {asText(batch.purchase_date) ? ` · 购于 ${asText(batch.purchase_date)}` : ''}
                              {asText(batch.expiry_date) ? ` · 到期 ${asText(batch.expiry_date)}` : ''}
                            </p>
                          ))}
                          {asText(item.deduction_note) ? (
                            <p className="ai-recipe-summary-note">{asText(item.deduction_note)}</p>
                          ) : null}
                        </>
                      ) : (
                        <p className="ai-recipe-summary-note">
                          {asText(item.deduction_note) || '还没有具体库存明细，确认前建议重新预览库存。'}
                        </p>
                      )}
                    </div>
                  </AiDraftItemCard>
                );
              })}
            </div>
          ) : (
            <p className="ai-recipe-summary-note">
              {presenceOnlyPreviewItems.length > 0
                ? '本次没有需要扣减数量的可计量库存，确认后将仅记录做菜和餐食。'
                : allowPartial && shortages.length > 0
                  ? '本次无需要扣减的现有库存，确认后将仅记录做菜和餐食。'
                  : '没有库存扣减项，确认前建议检查菜谱食材或重新生成做菜安排。'}
            </p>
          )}
          {presenceOnlyPreviewItems.length > 0 ? (
            <AiDraftImpactNote tone="neutral" title="仅记有无 · 不扣减库存">
              以下常备食材已确认在库，本次不会扣减数量：
              {Array.from(
                new Set(presenceOnlyPreviewItems.map((item) => asText(item.ingredient_name)).filter(Boolean)),
              ).join('、')}
              。
            </AiDraftImpactNote>
          ) : null}
        </div>

        {shortages.length === 0 ? (
          <div className="ai-recipe-draft-section ai-recipe-cook-subblock">
            <div className="ai-recipe-draft-section-head ai-recipe-draft-section-head-row">
              <div>
                <strong>缺少食材提醒</strong>
                <span>预览没有发现缺少的食材，可以按上方内容扣减库存。</span>
              </div>
              <StatusBadge size="compact" tone="success">库存充足</StatusBadge>
            </div>
          </div>
        ) : null}
      </AiDraftSection>
    </div>
  );
}
