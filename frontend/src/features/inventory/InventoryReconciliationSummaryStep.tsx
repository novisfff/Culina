import { useMemo } from 'react';
import type { InventoryReconciliationGroup } from '../../api/types/inventory';
import { convertQuantityToDefaultUnit } from '../../lib/ingredientUnits';
import {
  AVAILABILITY_LEVEL_LABELS,
  batchGroupBatches,
  batchGroupDefaultUnit,
  formatSubmitSummaryLines,
  isFoodBatchIntent,
  reconciliationGroupTargetKey,
  type BatchBackedReconciliationGroup,
  type BatchBackedReconciliationIntent,
  type InventoryReconciliationDraft,
  type ReconciliationIntent,
  type ReconciliationSubmitSummary,
} from './inventoryReconciliationModel';

function intentActionLabel(intent: ReconciliationIntent | null): string | null {
  if (!intent) return null;
  if (intent.kind === 'exact_ingredient') return '已加入本次盘点';
  if (intent.kind === 'presence_ingredient') return AVAILABILITY_LEVEL_LABELS[intent.availabilityLevel];
  return '已加入本次盘点';
}

export function InventoryReconciliationSummaryStep(props: {
  summary: ReconciliationSubmitSummary;
  draft: InventoryReconciliationDraft;
  groups: InventoryReconciliationGroup[];
}) {
  const lines = formatSubmitSummaryLines(props.summary);
  const groupByKey = useMemo(
    () => new Map(props.groups.map((group) => [reconciliationGroupTargetKey(group), group])),
    [props.groups],
  );

  function exactIntentSummary(
    group: BatchBackedReconciliationGroup,
    intent: BatchBackedReconciliationIntent,
  ) {
    const batches = batchGroupBatches(group);
    const unitProfile = {
      default_unit: batchGroupDefaultUnit(group),
      unit_conversions: group.unit_conversions ?? [],
    };
    const recorded = batches.reduce((sum, batch) => {
      const normalized = convertQuantityToDefaultUnit(
        unitProfile,
        Math.max(batch.remaining_quantity, 0),
        batch.unit,
      );
      return sum + (normalized ?? 0);
    }, 0);
    if (intent.action === 'confirm_all') {
      return `数量没问题 · 当前库存 ${Number(recorded.toFixed(2))} ${unitProfile.default_unit}`;
    }
    if (intent.action === 'set_absent') {
      const batchCount = batches.filter((batch) => batch.remaining_quantity > 0).length;
      return `清空 ${batchCount} 批库存 · ${Number(recorded.toFixed(2))} → 0 ${unitProfile.default_unit}`;
    }
    const updatesById = new Map(intent.updates.map((update) => [update.inventoryItemId, update]));
    const actualFromBatches = batches.reduce((sum, batch) => {
      const update = updatesById.get(batch.inventory_item_id);
      const normalized = convertQuantityToDefaultUnit(
        unitProfile,
        Number(update?.actualRemainingQuantity ?? batch.remaining_quantity),
        batch.unit,
      );
      return sum + (normalized ?? 0);
    }, 0);
    const actualFromCreates = intent.creates.reduce((sum, create) => {
      const normalized = convertQuantityToDefaultUnit(
        unitProfile,
        Number(create.actualRemainingQuantity),
        create.unit,
      );
      return sum + (normalized ?? 0);
    }, 0);
    const clearedCount = intent.updates.filter(
      (update) => Number(update.actualRemainingQuantity) === 0,
    ).length;
    return `${Number(recorded.toFixed(2))} → ${Number((actualFromBatches + actualFromCreates).toFixed(2))} ${unitProfile.default_unit} · ${clearedCount > 0 ? `清空 ${clearedCount} 批库存` : '按库存明细修正'}`;
  }

  function intentTone(intent: ReconciliationIntent): { label: string; tone: 'success' | 'warning' | 'danger' } {
    if (intent.kind === 'exact_ingredient') {
      if (intent.action === 'confirm_all') return { label: '确认', tone: 'success' };
      if (intent.action === 'set_absent') return { label: '清空', tone: 'danger' };
      return { label: '调整', tone: 'warning' };
    }
    if (intent.kind === 'presence_ingredient') {
      if (intent.availabilityLevel === 'absent') return { label: '清空', tone: 'danger' };
      if (intent.availabilityLevel === 'low') return { label: '少量', tone: 'warning' };
      return { label: '确认', tone: 'success' };
    }
    if (isFoodBatchIntent(intent)) {
      if (intent.action === 'confirm_all') return { label: '确认', tone: 'success' };
      if (intent.action === 'set_absent') return { label: '清空', tone: 'danger' };
      return { label: '调整', tone: 'warning' };
    }
    if (intent.action === 'confirm') return { label: '确认', tone: 'success' };
    if (intent.stockQuantity === '0') return { label: '清空', tone: 'danger' };
    return { label: '调整', tone: 'warning' };
  }

  return (
    <section className="inventory-reconciliation-summary-step" aria-label="确认摘要">
      {lines.length === 0 ? (
        <p className="subtle">没有可提交的改动。</p>
      ) : (
        <div className="inventory-reconciliation-summary-bar" aria-label="变更统计">
          <span>
            本次提交 <strong>{props.summary.totalTouched}</strong> 项
          </span>
          {lines.map((line) => (
            <span key={line.label}>
              {line.label} <strong>{line.count}</strong> 项
            </span>
          ))}
        </div>
      )}
      <div className="inventory-reconciliation-list-head">
        <div className="inventory-reconciliation-list-title">
          <span>确认这些库存调整</span>
          <em>{props.summary.totalTouched} 项</em>
        </div>
        <span className="inventory-reconciliation-list-hint">未改动的库存不会变化</span>
      </div>
      <ul className="inventory-reconciliation-submit-list">
        {props.draft.intents.map((intent) => {
          const key = intentTargetKeySafe(intent);
          const group = groupByKey.get(key);
          const title =
            group == null
              ? key
              : group.kind === 'food'
                ? group.food_name
                : group.ingredient_name;
          const badge = intentTone(intent);
          return (
            <li key={key} className="inventory-reconciliation-submit-item">
              <div>
                <strong>{title}</strong>
                <span>
                  {group?.kind === 'exact_ingredient' && intent.kind === 'exact_ingredient'
                    ? exactIntentSummary(group, intent)
                    : group?.kind === 'food' && intent.kind === 'food' && isFoodBatchIntent(intent)
                      ? exactIntentSummary(group, intent)
                      : intentActionLabel(intent)}
                </span>
              </div>
              <span className={`inventory-reconciliation-submit-badge tone-${badge.tone}`}>
                {badge.label}
              </span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function intentTargetKeySafe(intent: ReconciliationIntent) {
  if (intent.kind === 'exact_ingredient') return `exact_ingredient:${intent.ingredientId}`;
  if (intent.kind === 'presence_ingredient') return `presence_ingredient:${intent.ingredientId}`;
  return `food:${intent.foodId}`;
}
