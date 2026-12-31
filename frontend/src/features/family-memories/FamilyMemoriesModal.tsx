import { useEffect, useId, useMemo, useRef, useState, type FormEvent } from 'react';
import { isApiError } from '../../api/client';
import type { FamilyMemory } from '../../api/types';
import {
  ActionButton,
  ConfirmDialog,
  DatePickerField,
  OptionChipGroup,
  StateBlock,
  StatusBadge,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../components/ui-kit';
import { todayKey } from '../../lib/date';
import { formatDateTime } from '../../lib/ui';
import {
  buildCreateFamilyMemoryPayload,
  buildUpdateFamilyMemoryPayload,
  createEmptyFamilyMemoryForm,
  filterFamilyMemories,
  formatMemoryExpiryLabel,
  memoryToFormState,
  summarizeFamilyMemoryCounts,
  validateFamilyMemoryForm,
  type FamilyMemoryFormState,
} from './familyMemoriesModel';
import {
  FAMILY_MEMORY_CATEGORY_LABELS,
  FAMILY_MEMORY_CATEGORY_OPTIONS,
  FAMILY_MEMORY_FILTER_OPTIONS,
  FAMILY_MEMORY_SCOPE_DESCRIPTIONS,
  FAMILY_MEMORY_SCOPE_LABELS,
  FAMILY_MEMORY_SCOPE_OPTIONS,
  FAMILY_MEMORY_SOURCE_LABELS,
  type FamilyMemoryFilterScope,
} from './familyMemoriesOptions';
import { useFamilyMemoriesQuery, useFamilyMemoryMutations } from './useFamilyMemories';

type EditorMode =
  | { kind: 'closed' }
  | { kind: 'create' }
  | { kind: 'edit'; memory: FamilyMemory };

function errorMessageFromUnknown(error: unknown, fallback: string): string {
  if (isApiError(error)) return error.message || fallback;
  if (error instanceof Error && error.message.trim()) return error.message;
  return fallback;
}

export function FamilyMemoriesModal(props: {
  open: boolean;
  familyId?: string | null;
  onClose: () => void;
}) {
  const titleId = useId();
  const formRef = useRef<HTMLFormElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const [filterScope, setFilterScope] = useState<FamilyMemoryFilterScope>('all');
  const [includeExpired, setIncludeExpired] = useState(false);
  const [editorMode, setEditorMode] = useState<EditorMode>({ kind: 'closed' });
  const [form, setForm] = useState<FamilyMemoryFormState>(() => createEmptyFamilyMemoryForm('member'));
  const [formError, setFormError] = useState<string | null>(null);
  const [hasVersionConflict, setHasVersionConflict] = useState(false);
  const [pendingDelete, setPendingDelete] = useState<FamilyMemory | null>(null);

  const memoriesQuery = useFamilyMemoriesQuery({
    familyId: props.familyId,
    includeExpired,
    enabled: props.open,
  });
  const { createMutation, updateMutation, deleteMutation, isMutating } = useFamilyMemoryMutations();

  const allItems = memoriesQuery.data?.items ?? [];
  const visibleItems = useMemo(
    () => filterFamilyMemories(allItems, filterScope),
    [allItems, filterScope],
  );
  const counts = useMemo(() => summarizeFamilyMemoryCounts(allItems), [allItems]);
  const activeEditMemoryId = editorMode.kind === 'edit' ? editorMode.memory.id : '';

  useEffect(() => {
    if (!props.open) {
      setEditorMode({ kind: 'closed' });
      setFormError(null);
      setHasVersionConflict(false);
      setPendingDelete(null);
    }
  }, [props.open]);

  useEffect(() => {
    if (!props.open || editorMode.kind === 'closed') return;
    const formEl = formRef.current;
    if (formEl && typeof formEl.scrollIntoView === 'function') {
      const reducedMotion =
        typeof window !== 'undefined' &&
        typeof window.matchMedia === 'function' &&
        window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      formEl.scrollIntoView({
        behavior: reducedMotion ? 'auto' : 'smooth',
        block: 'start',
      });
    }
    textareaRef.current?.focus({ preventScroll: true });
  }, [props.open, editorMode.kind, activeEditMemoryId]);

  if (!props.open) return null;

  const openCreateForm = () => {
    setFormError(null);
    setHasVersionConflict(false);
    setForm(createEmptyFamilyMemoryForm(filterScope === 'family' ? 'family' : 'member'));
    setEditorMode({ kind: 'create' });
  };

  const openEditForm = (memory: FamilyMemory) => {
    setFormError(null);
    setHasVersionConflict(false);
    setForm(memoryToFormState(memory));
    setEditorMode({ kind: 'edit', memory });
  };

  const closeEditor = () => {
    if (isMutating) return;
    setFormError(null);
    setHasVersionConflict(false);
    setEditorMode({ kind: 'closed' });
  };

  const handleReloadAfterConflict = async () => {
    if (editorMode.kind !== 'edit') return;
    const result = await memoriesQuery.refetch();
    const latest = result.data?.items.find((item) => item.id === editorMode.memory.id);
    setHasVersionConflict(false);
    if (!latest) {
      setEditorMode({ kind: 'closed' });
      setFormError('这条记忆已被删除，列表已刷新。');
      return;
    }
    setEditorMode({ kind: 'edit', memory: latest });
    setForm(memoryToFormState(latest));
    setFormError(null);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (isMutating) return;
    const validation = validateFamilyMemoryForm(form);
    if (validation) {
      setFormError(validation);
      return;
    }
    setFormError(null);
    setHasVersionConflict(false);
    try {
      if (editorMode.kind === 'create') {
        await createMutation.mutateAsync(buildCreateFamilyMemoryPayload(form));
      } else if (editorMode.kind === 'edit') {
        await updateMutation.mutateAsync({
          memoryId: editorMode.memory.id,
          payload: buildUpdateFamilyMemoryPayload(editorMode.memory, form),
        });
      }
      setEditorMode({ kind: 'closed' });
    } catch (error) {
      if (isApiError(error) && error.status === 409) {
        setHasVersionConflict(true);
      }
      setFormError(errorMessageFromUnknown(error, '保存失败，请稍后重试。'));
    }
  };

  const handleConfirmDelete = async () => {
    if (!pendingDelete || deleteMutation.isPending) return;
    try {
      await deleteMutation.mutateAsync({
        memoryId: pendingDelete.id,
        expectedRowVersion: pendingDelete.row_version,
      });
      if (editorMode.kind === 'edit' && editorMode.memory.id === pendingDelete.id) {
        setEditorMode({ kind: 'closed' });
      }
      setPendingDelete(null);
    } catch (error) {
      setPendingDelete(null);
      setFormError(errorMessageFromUnknown(error, '删除失败，请刷新后重试。'));
    }
  };

  const editingMemory = editorMode.kind === 'edit' ? editorMode.memory : null;
  const scopeOptions = FAMILY_MEMORY_SCOPE_OPTIONS.map((option) => ({
    ...option,
    disabled:
      isMutating
      || (
        editingMemory !== null
        && editingMemory.scope === 'family'
        && option.value === 'member'
        && !editingMemory.can_convert_to_member
      ),
  }));

  return (
    <>
      <WorkspaceOverlayFrame
        labelledBy={titleId}
        busy={isMutating}
        closeOnBackdrop={!isMutating && !pendingDelete}
        onClose={props.onClose}
      >
        <WorkspaceModal
          title="小灶记住的事"
          eyebrow="AI 家庭上下文"
          titleId={titleId}
          size="medium"
          className="family-memories-modal"
          description="管理厨具条件、做饭习惯与临时约束；公开家庭会话仅使用「共享给全家」记忆，严防个人隐私外泄。"
          busy={isMutating}
          onClose={props.onClose}
          footerInfo={
            allItems.length > 0
              ? `当前可见 ${counts.total} 条（共享 ${counts.familyCount} · 仅我可见 ${counts.memberCount}）`
              : '仅在明确保存后生效，随时可修改或删除'
          }
          footerActions={
            editorMode.kind === 'closed' ? (
              <ActionButton type="button" tone="primary" onClick={openCreateForm} disabled={isMutating}>
                新增一条记忆
              </ActionButton>
            ) : (
              <ActionButton type="button" tone="secondary" onClick={closeEditor} disabled={isMutating}>
                返回列表
              </ActionButton>
            )
          }
        >
          <div className="family-memories-shell">
            <div className="family-memories-boundary-note">
              <svg className="family-memories-boundary-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <circle cx="12" cy="12" r="10" />
                <path d="M12 16v-4" />
                <path d="M12 8h.01" />
              </svg>
              <p>
                <strong>使用边界：</strong>
                过敏、蚕豆病等长期忌口请前往「家庭设置 → 家庭/成员资料」维护；这里专门记录厨具条件、做饭时长、口味细微补充和带期限的临时约束。
              </p>
            </div>

            <div className="family-memories-toolbar">
              <OptionChipGroup
                ariaLabel="按可见范围筛选记忆"
                size="small"
                value={filterScope}
                options={FAMILY_MEMORY_FILTER_OPTIONS}
                onChange={setFilterScope}
              />
              <div className="family-memories-toolbar-right">
                <button
                  type="button"
                  role="switch"
                  aria-checked={includeExpired}
                  className={includeExpired ? 'family-memories-switch is-checked' : 'family-memories-switch'}
                  onClick={() => setIncludeExpired((current) => !current)}
                >
                  <span className="family-memories-switch-track" aria-hidden="true">
                    <span className="family-memories-switch-thumb" />
                  </span>
                  <span>显示已过期</span>
                </button>
              </div>
            </div>

            {editorMode.kind !== 'closed' ? (
              <form ref={formRef} className="family-memories-form" onSubmit={(event) => void handleSubmit(event)}>
                <div className="family-memories-form-head">
                  <h3>{editorMode.kind === 'create' ? '新增一条记忆' : '编辑记忆'}</h3>
                  <ActionButton type="button" tone="tertiary" size="compact" onClick={closeEditor} disabled={isMutating}>
                    收起
                  </ActionButton>
                </div>

                <div className="family-memories-field">
                  <span className="family-memories-field-label">可见范围</span>
                  <OptionChipGroup
                    ariaLabel="选择记忆可见范围"
                    size="small"
                    value={form.scope}
                    options={scopeOptions}
                    onChange={(nextScope) => setForm((current) => ({ ...current, scope: nextScope }))}
                  />
                  <p className="family-memories-field-hint">{FAMILY_MEMORY_SCOPE_DESCRIPTIONS[form.scope]}</p>
                  {editingMemory && editingMemory.scope === 'family' && !editingMemory.can_convert_to_member ? (
                    <p className="family-memories-field-hint">仅创建者或家庭主理人可以将家庭共享记忆转为仅自己可见。</p>
                  ) : null}
                </div>

                <div className="family-memories-field">
                  <span className="family-memories-field-label">分类</span>
                  <OptionChipGroup
                    ariaLabel="选择记忆分类"
                    size="small"
                    value={form.category}
                    options={FAMILY_MEMORY_CATEGORY_OPTIONS}
                    onChange={(nextCategory) => setForm((current) => ({ ...current, category: nextCategory }))}
                  />
                </div>

                <label className="family-memories-field">
                  <span className="family-memories-field-label">记忆内容</span>
                  <textarea
                    ref={textareaRef}
                    className="family-memories-textarea"
                    value={form.content}
                    maxLength={500}
                    disabled={isMutating}
                    placeholder="例如：家里没有烤箱只有空气炸锅；工作日晚上做饭尽量不超过 30 分钟"
                    onChange={(event) => setForm((current) => ({ ...current, content: event.target.value }))}
                  />
                  <span className="family-memories-field-hint">{form.content.trim().length} / 500 字</span>
                </label>

                <div className="family-memories-field">
                  <span className="family-memories-field-label">到期日期（可选）</span>
                  <DatePickerField
                    ariaLabel="选择记忆到期日期"
                    value={form.expiresDate}
                    min={todayKey()}
                    allowClear
                    disabled={isMutating}
                    placeholder="长期有效（不设置过期）"
                    onChange={(nextDate) => setForm((current) => ({ ...current, expiresDate: nextDate }))}
                  />
                  <p className="family-memories-field-hint">适合“这周减脂”“孩子这几天清淡饮食”等临时约束，到期后自动失效。</p>
                </div>

                {formError ? (
                  <div className="family-memories-form-error" role="alert">
                    <span>{formError}</span>
                    {hasVersionConflict && editorMode.kind === 'edit' ? (
                      <ActionButton
                        type="button"
                        tone="tertiary"
                        size="compact"
                        disabled={isMutating || memoriesQuery.isFetching}
                        onClick={() => void handleReloadAfterConflict()}
                      >
                        重新载入最新内容
                      </ActionButton>
                    ) : null}
                  </div>
                ) : null}

                <div className="family-memories-form-actions">
                  <ActionButton type="button" tone="secondary" onClick={closeEditor} disabled={isMutating}>
                    取消
                  </ActionButton>
                  <ActionButton
                    tone="primary"
                    type="submit"
                    aria-busy={createMutation.isPending || updateMutation.isPending}
                    disabled={isMutating}
                  >
                    {createMutation.isPending || updateMutation.isPending
                      ? '保存中…'
                      : editorMode.kind === 'create'
                        ? '保存记忆'
                        : '保存修改'}
                  </ActionButton>
                </div>
              </form>
            ) : null}

            {formError && editorMode.kind === 'closed' ? (
              <p className="family-memories-form-error" role="alert">{formError}</p>
            ) : null}

            {memoriesQuery.isError && memoriesQuery.data ? (
              <div className="family-memories-refresh-note" role="status">
                <span>记忆列表刷新失败，当前显示的是上次加载的结果。</span>
                <ActionButton type="button" tone="tertiary" size="compact" onClick={() => void memoriesQuery.refetch()}>
                  重试
                </ActionButton>
              </div>
            ) : null}

            {memoriesQuery.isLoading ? (
              <StateBlock status="loading" title="正在读取小灶记住的事…" description="按当前账号权限加载共享与个人记忆。" />
            ) : memoriesQuery.isError && !memoriesQuery.data ? (
              <StateBlock
                status="error"
                title="记忆列表加载失败"
                description={errorMessageFromUnknown(memoriesQuery.error, '请稍后重试。')}
                actionLabel="重新加载"
                onAction={() => void memoriesQuery.refetch()}
              />
            ) : visibleItems.length === 0 ? (
              <StateBlock
                status="empty"
                title={allItems.length === 0 ? '小灶还没有记住特别的习惯' : '当前筛选下没有记忆条目'}
                description={
                  allItems.length === 0
                    ? '你可以手动新增一条，或在对话里直接说“记住我家没有烤箱只有空气炸锅”。'
                    : '切换上方可见范围或勾选“显示已过期”查看其他条目。'
                }
                actionLabel={editorMode.kind === 'closed' ? '新增一条记忆' : undefined}
                onAction={editorMode.kind === 'closed' ? openCreateForm : undefined}
              />
            ) : (
              <div className="family-memories-list">
                {visibleItems.map((memory) => {
                  const expiryLabel = formatMemoryExpiryLabel(memory.expires_at, memory.is_expired);
                  const categoryLabel = FAMILY_MEMORY_CATEGORY_LABELS[memory.category];
                  const scopeLabel = FAMILY_MEMORY_SCOPE_LABELS[memory.scope] ?? '仅我可见';
                  const sourceLabel = FAMILY_MEMORY_SOURCE_LABELS[memory.source_type] ?? '手动添加';
                  return (
                    <article
                      key={memory.id}
                      className={memory.is_expired ? 'family-memories-item is-expired' : 'family-memories-item'}
                    >
                      <div className="family-memories-item-top">
                        <div className="family-memories-item-meta">
                          <StatusBadge tone={memory.scope === 'family' ? 'info' : 'plan'}>
                            {scopeLabel}
                          </StatusBadge>
                          {categoryLabel ? (
                            <StatusBadge tone="neutral">
                              {categoryLabel}
                            </StatusBadge>
                          ) : null}
                          {memory.is_expired ? (
                            <StatusBadge tone="warning">已过期</StatusBadge>
                          ) : null}
                        </div>
                        {(memory.can_edit || memory.can_delete) ? (
                          <div className="family-memories-item-actions">
                            {memory.can_edit ? (
                              <ActionButton
                                type="button"
                                tone="tertiary"
                                size="compact"
                                disabled={isMutating}
                                onClick={() => openEditForm(memory)}
                              >
                                编辑
                              </ActionButton>
                            ) : null}
                            {memory.can_delete ? (
                              <ActionButton
                                type="button"
                                tone="tertiary"
                                size="compact"
                                className="family-memories-delete-trigger"
                                disabled={isMutating}
                                onClick={() => setPendingDelete(memory)}
                              >
                                删除
                              </ActionButton>
                            ) : null}
                          </div>
                        ) : null}
                      </div>
                      <p className="family-memories-item-content">{memory.content}</p>
                      <div className="family-memories-item-foot">
                        <div className="family-memories-item-submeta">
                          <span>{sourceLabel}</span>
                          {expiryLabel ? <span>{expiryLabel}</span> : null}
                        </div>
                        <span className="family-memories-item-updated">更新于 {formatDateTime(memory.updated_at)}</span>
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </div>
        </WorkspaceModal>
      </WorkspaceOverlayFrame>

      <ConfirmDialog
        open={Boolean(pendingDelete)}
        portal
        title="确认删除这条记忆？"
        description={
          pendingDelete
            ? `删除后小灶将不再参考「${pendingDelete.content}」。之后可随时重新添加。`
            : ''
        }
        confirmLabel="确认删除"
        cancelLabel="保留"
        tone="danger"
        isSubmitting={deleteMutation.isPending}
        onConfirm={() => void handleConfirmDelete()}
        onCancel={() => {
          if (!deleteMutation.isPending) setPendingDelete(null);
        }}
      />
    </>
  );
}
