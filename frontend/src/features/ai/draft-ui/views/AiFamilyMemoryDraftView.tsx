import type { AiApprovalRequest, FamilyMemoryCategory, FamilyMemoryScope } from '../../../../api/types';
import { DatePickerField, OptionChipGroup } from '../../../../components/ui-kit';
import { todayKey } from '../../../../lib/date';
import {
  FAMILY_MEMORY_CATEGORY_LABELS,
  FAMILY_MEMORY_CATEGORY_OPTIONS,
  FAMILY_MEMORY_SCOPE_DESCRIPTIONS,
  FAMILY_MEMORY_SCOPE_LABELS,
  FAMILY_MEMORY_SCOPE_OPTIONS,
} from '../../../family-memories/familyMemoriesOptions';
import { isoToDateInputKey } from '../../../family-memories/familyMemoriesModel';
import { asText } from '../../approvals/aiDraftValueUtils';
import { AiDraftImpactNote } from '../AiDraftImpactNote';
import { AiDraftResolvedSummary } from '../AiDraftResolvedSummary';
import { AiDraftSection } from '../AiDraftSection';
import { AiDraftSummaryCard } from '../AiDraftSummaryCard';

type DraftRecord = Record<string, unknown>;

function resolvedStatus(status: string): 'approved' | 'rejected' | 'expired' | 'cancelled' | 'canceled' {
  if (status === 'approved' || status === 'rejected' || status === 'expired' || status === 'cancelled' || status === 'canceled') {
    return status;
  }
  return 'expired';
}

function normalizeScope(value: unknown): FamilyMemoryScope {
  return asText(value) === 'family' ? 'family' : 'member';
}

function normalizeCategory(value: unknown): FamilyMemoryCategory {
  const raw = asText(value);
  if (raw === 'appliance' || raw === 'routine' || raw === 'preference' || raw === 'temporary_constraint' || raw === 'recipe_note') {
    return raw;
  }
  return 'preference';
}

export function validateFamilyMemoryDraftForSubmit(draft: DraftRecord): string {
  const action = asText(draft.action, 'create');
  if (action === 'delete') return '';
  const content = asText(draft.content).trim();
  if (!content) return '请先填写希望小灶记住的内容。';
  if (content.length > 500) return '记忆内容不能超过 500 个字。';
  const expiresRaw = asText(draft.expiresAt).trim();
  if (expiresRaw && /^\d{4}-\d{2}-\d{2}$/.test(expiresRaw) && expiresRaw < todayKey()) {
    return '到期日期不能早于今天。';
  }
  return '';
}

export function AiFamilyMemoryDraftView(props: {
  draft: DraftRecord;
  readonly: boolean;
  status: AiApprovalRequest['status'];
  onDraftChange: (next: DraftRecord) => void;
}) {
  const action = asText(props.draft.action, 'create');
  const scope = normalizeScope(props.draft.scope);
  const category = normalizeCategory(props.draft.category);
  const content = asText(props.draft.content);
  const expiresDate = props.draft.clearExpiresAt ? '' : isoToDateInputKey(asText(props.draft.expiresAt));

  const summaryItems = [
    { label: '可见范围', value: FAMILY_MEMORY_SCOPE_LABELS[scope] },
    { label: '分类', value: FAMILY_MEMORY_CATEGORY_LABELS[category] },
    ...(expiresDate ? [{ label: '有效至', value: expiresDate }] : []),
  ];

  if (props.status !== 'pending') {
    const verb = action === 'delete' ? '删除' : action === 'update' ? '更新' : '记住';
    const title = props.status === 'approved'
      ? `已${verb}这条记忆`
      : props.status === 'rejected'
        ? `暂未${verb}这条记忆`
        : '这条记忆建议已过期';
    return (
      <div className="ai-recipe-editor ai-confirmation-editor">
        <AiDraftResolvedSummary
          status={resolvedStatus(props.status)}
          title={title}
          summary={content || '家庭记忆'}
        >
          <dl className="ai-draft-summary-items">
            {summaryItems.map((item) => (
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

  const updateDraft = (patch: DraftRecord) => {
    props.onDraftChange({ ...props.draft, ...patch });
  };

  if (action === 'delete') {
    return (
      <div className="ai-recipe-editor ai-confirmation-editor">
        <AiDraftSummaryCard title="确认遗忘这条记忆" items={summaryItems} />
        <AiDraftImpactNote tone="warning" title="将移除记忆">
          确认后将移除「{content || '这条记忆'}」，小灶后续建议将不再参考它。
        </AiDraftImpactNote>
      </div>
    );
  }

  return (
    <div className="ai-recipe-editor ai-confirmation-editor">
      <AiDraftSummaryCard
        title={action === 'update' ? '更新小灶记住的事' : '新增小灶记住的事'}
        items={summaryItems}
      />
      <AiDraftSection title="可见范围与分类">
        <div className="ai-memory-draft-chip-block">
          <span className="ai-memory-draft-chip-label">可见范围</span>
          <OptionChipGroup
            ariaLabel="选择记忆可见范围"
            size="small"
            value={scope}
            options={FAMILY_MEMORY_SCOPE_OPTIONS.map((option) => ({ ...option, disabled: props.readonly }))}
            onChange={(nextScope) => updateDraft({ scope: nextScope })}
          />
          <p className="ai-memory-draft-scope-note">
            {FAMILY_MEMORY_SCOPE_DESCRIPTIONS[scope]}
          </p>
        </div>
        <div className="ai-memory-draft-chip-block">
          <span className="ai-memory-draft-chip-label">记忆分类</span>
          <OptionChipGroup
            ariaLabel="选择记忆分类"
            size="small"
            value={category}
            options={FAMILY_MEMORY_CATEGORY_OPTIONS.map((option) => ({ ...option, disabled: props.readonly }))}
            onChange={(nextCategory) => updateDraft({ category: nextCategory })}
          />
        </div>
      </AiDraftSection>
      <AiDraftSection title="记忆内容与有效期">
        <label className="ai-resource-field ai-confirmation-copy-field">
          <span>要记住的内容</span>
          <textarea
            className="text-input"
            rows={3}
            maxLength={500}
            value={content}
            disabled={props.readonly}
            placeholder="填写厨具条件、做饭习惯或临时约束"
            onChange={(event) => updateDraft({ content: event.target.value })}
          />
        </label>
        <div className="ai-resource-field ai-memory-draft-expiry">
          <span>到期日期（可选）</span>
          <DatePickerField
            ariaLabel="记忆到期日期"
            value={expiresDate}
            min={todayKey()}
            allowClear
            disabled={props.readonly}
            placeholder="长期有效"
            onChange={(nextDate) => {
              if (nextDate) {
                updateDraft({ expiresAt: nextDate, clearExpiresAt: undefined });
              } else {
                const next = { ...props.draft };
                delete next.expiresAt;
                if (action === 'update') {
                  next.clearExpiresAt = true;
                }
                props.onDraftChange(next);
              }
            }}
          />
        </div>
      </AiDraftSection>
    </div>
  );
}
