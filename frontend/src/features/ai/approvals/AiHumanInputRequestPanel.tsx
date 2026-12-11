import { useEffect, useRef, useState } from 'react';
import type { AiHumanInputRequest, AiHumanInputResponse, AiMessage } from '../../../api/types';

export type AiHumanInputResponseSubmit = (
  message: AiMessage,
  request: AiHumanInputRequest,
  response: { selected_option_ids?: string[]; text?: string },
) => Promise<void>;

type PendingHumanInputOption = {
  id: string;
  label: string;
};

function buildHumanInputAnswerSummary(request: AiHumanInputRequest, selectedIds: string[], text: string) {
  const selectedLabels = selectedIds
    .map((id) => request.options.find((option) => option.id === id)?.label)
    .filter((label): label is string => Boolean(label));
  const trimmedText = text.trim();
  return [...selectedLabels, trimmedText].filter(Boolean).join('；');
}

function humanInputResponseSummary(request: AiHumanInputRequest, response?: AiHumanInputResponse | null) {
  if (!response) return '';
  return response.summary?.trim() || buildHumanInputAnswerSummary(request, response.selectedOptionIds ?? [], response.text ?? '');
}

export function HumanInputRequestPanel({
  message,
  request,
  isLatest,
  isPending,
  isCancelled,
  response,
  onResponse,
  onCancelRun,
  isCancellingRun = false,
}: {
  message: AiMessage;
  request: AiHumanInputRequest;
  isLatest: boolean;
  isPending: boolean;
  isCancelled: boolean;
  response?: AiHumanInputResponse | null;
  onResponse?: AiHumanInputResponseSubmit;
  onCancelRun?: () => void;
  isCancellingRun?: boolean;
}) {
  const persistedAnswerSummary = humanInputResponseSummary(request, response);
  const [selectedIds, setSelectedIds] = useState<string[]>(response?.selectedOptionIds ?? []);
  const [text, setText] = useState(response?.text ?? '');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isAnswered, setIsAnswered] = useState(!isPending);
  const [isExpanded, setIsExpanded] = useState(isPending);
  const [isManualOpen, setIsManualOpen] = useState(request.inputMode === 'text' || (request.inputMode === 'choice_or_text' && request.options.length === 0));
  const [submittedAnswerSummary, setSubmittedAnswerSummary] = useState(persistedAnswerSummary);
  const [pendingOption, setPendingOption] = useState<PendingHumanInputOption | null>(null);
  const [error, setError] = useState('');
  const rootRef = useRef<HTMLDivElement | null>(null);
  const bodyWrapperRef = useRef<HTMLDivElement | null>(null);
  const manualPanelRef = useRef<HTMLDivElement | null>(null);
  const didToggleManualRef = useRef(false);
  const canChoose = request.inputMode === 'choice' || request.inputMode === 'choice_or_text';
  const canType = request.inputMode === 'text' || request.inputMode === 'choice_or_text';
  const hasOptions = canChoose && request.options.length > 0;
  const allowMultiple = Boolean(request.allowMultiple) && hasOptions;
  const manualText = text.trim();
  const hasManualAnswer = manualText.length > 0 || (allowMultiple && selectedIds.length > 0) || !request.required;
  const hasMultipleChoiceAnswer = selectedIds.length > 0 || !request.required;
  const isResolved = isCancelled || isAnswered || !isPending;
  const isInteractive = isLatest && isPending && !isResolved && Boolean(onResponse);
  const isDisabled = !isInteractive || isSubmitting || isCancellingRun;
  const isCollapsed = isResolved && !isExpanded;
  const answerSummary = isCancelled ? '' : submittedAnswerSummary || persistedAnswerSummary || (isResolved ? '已提交回答' : '');
  const resolvedHasCustomText = isResolved && !isCancelled && selectedIds.length === 0 && Boolean(answerSummary);
  const resolvedExpandLabel = hasOptions ? '查看选项' : '查看详情';

  useEffect(() => {
    if (isCancelled) {
      setSelectedIds([]);
      setText('');
      setSubmittedAnswerSummary('');
      setIsSubmitting(false);
      setIsAnswered(false);
      setIsExpanded(false);
      setPendingOption(null);
      setError('');
      return;
    }
    if (!isPending) {
      setIsAnswered(true);
      setIsExpanded(false);
    }
  }, [isCancelled, isPending]);

  useEffect(() => {
    if (!response) return;
    setSelectedIds(response.selectedOptionIds ?? []);
    setText(response.text ?? '');
    setSubmittedAnswerSummary(persistedAnswerSummary);
  }, [persistedAnswerSummary, response]);

  useEffect(() => {
    const wrapper = bodyWrapperRef.current;
    if (!wrapper) return;
    if (isCollapsed) {
      wrapper.setAttribute('inert', '');
    } else {
      wrapper.removeAttribute('inert');
    }
  }, [isCollapsed]);

  useEffect(() => {
    if (!isLatest || !isPending || isResolved) return;
    rootRef.current?.scrollIntoView?.({ block: 'nearest' });
  }, [isLatest, isPending, isResolved]);

  useEffect(() => {
    if (!isManualOpen || !didToggleManualRef.current) return;
    didToggleManualRef.current = false;
    manualPanelRef.current?.scrollIntoView?.({ block: 'nearest' });
  }, [isManualOpen]);

  const submitResponse = async ({ selectedOptionIds, answerText, summary }: {
    selectedOptionIds: string[];
    answerText?: string;
    summary: string;
  }) => {
    if (!onResponse || isDisabled) return;
    const previousSelectedIds = selectedIds;
    const previousSubmittedAnswerSummary = submittedAnswerSummary;
    const previousIsAnswered = isAnswered;
    const previousIsExpanded = isExpanded;
    const previousPendingOption = pendingOption;
    setError('');
    setIsSubmitting(true);
    setSelectedIds(selectedOptionIds);
    setSubmittedAnswerSummary(summary || '已提交回答');
    setIsAnswered(true);
    setIsExpanded(false);
    setPendingOption(null);
    try {
      await onResponse(message, request, { selected_option_ids: selectedOptionIds, text: answerText || undefined });
    } catch (err) {
      setSelectedIds(previousSelectedIds);
      setSubmittedAnswerSummary(previousSubmittedAnswerSummary);
      setIsAnswered(previousIsAnswered);
      setIsExpanded(previousIsAnswered ? previousIsExpanded : true);
      setPendingOption(previousPendingOption);
      setError(err instanceof Error ? err.message : '提交失败，请稍后重试。');
    } finally {
      setIsSubmitting(false);
    }
  };

  const submitChoice = (option: PendingHumanInputOption) => {
    void submitResponse({ selectedOptionIds: [option.id], summary: option.label });
  };

  const handleChoiceClick = (option: PendingHumanInputOption) => {
    if (isDisabled) return;
    if (allowMultiple) {
      setError('');
      setSelectedIds((current) => (
        current.includes(option.id)
          ? current.filter((id) => id !== option.id)
          : [...current, option.id]
      ));
      return;
    }
    if (isManualOpen && manualText.length > 0) {
      setPendingOption(option);
      return;
    }
    submitChoice(option);
  };

  const submitMultipleChoices = () => {
    if (!hasMultipleChoiceAnswer || isDisabled) return;
    const answerText = isManualOpen ? manualText : '';
    void submitResponse({
      selectedOptionIds: selectedIds,
      answerText: answerText || undefined,
      summary: buildHumanInputAnswerSummary(request, selectedIds, answerText) || '已提交回答',
    });
  };

  const submitManual = () => {
    if (!hasManualAnswer || isDisabled) return;
    const nextSelectedIds = allowMultiple ? selectedIds : [];
    void submitResponse({
      selectedOptionIds: nextSelectedIds,
      answerText: manualText || undefined,
      summary: buildHumanInputAnswerSummary(request, nextSelectedIds, text) || '已提交回答',
    });
  };

  const confirmPendingOption = () => {
    if (!pendingOption) return;
    setText('');
    setIsManualOpen(false);
    submitChoice(pendingOption);
  };

  return (
    <div ref={rootRef} className={`ai-message-part ai-human-input-request${isResolved ? ' is-resolved' : ''}${isCancelled ? ' is-cancelled' : ''}`}>
      <section
        className={`ai-approval-panel ai-human-input-card ai-human-input-surface ${isResolved && !isExpanded ? 'is-collapsed is-human-input-resolved' : 'is-expanded'}${isResolved && !isCancelled ? ' is-answered-surface' : ''}${isCancelled ? ' is-cancelled-surface' : ''}`}
        aria-label={isResolved ? (isCancelled ? '已取消的补充问题' : '已提交的补充问题') : '需要补充信息'}
      >
        {isResolved ? (
          <div className="ai-approval-head-shell ai-human-input-resolved-head">
            <div className="ai-human-input-resolved-topbar">
              <div className="ai-human-input-resolved-status-group">
                <span
                  className={`ai-human-input-resolved-mark${isCancelled ? ' is-cancelled' : ''}`}
                  aria-hidden="true"
                >
                  {isCancelled ? (
                    <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M18 6 6 18M6 6l12 12" />
                    </svg>
                  ) : (
                    <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="2.8" strokeLinecap="round" strokeLinejoin="round">
                      <polyline points="20 6 9 17 4 12" />
                    </svg>
                  )}
                </span>
                <span className={`ai-approval-status ${isCancelled ? 'status-cancelled' : 'status-approved'}`}>
                  {isCancelled ? '已取消' : '已提交'}
                </span>
              </div>
              <span className="ai-human-input-expand-cue" aria-hidden="true">
                <span>{isExpanded ? '收起' : resolvedExpandLabel}</span>
                <span className={`ai-approval-toggle-icon ${isExpanded ? 'is-expanded' : ''}`}>
                  <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
                    <polyline points="6 9 12 15 18 9" />
                  </svg>
                </span>
              </span>
            </div>
            <div className="ai-human-input-resolved-copy">
              <h3 className="ai-approval-heading ai-human-input-question">
                <button
                  className="ai-approval-head ai-human-input-toggle-btn"
                  type="button"
                  aria-expanded={isExpanded}
                  onClick={() => setIsExpanded((current) => !current)}
                >
                  {request.question}
                </button>
              </h3>
              {isExpanded && request.reason ? <p className="ai-human-input-reason">{request.reason}</p> : null}
              {isCancelled ? (
                <p className="ai-human-input-cancelled-summary">这次处理已取消，回答未提交</p>
              ) : (
                <div className="ai-human-input-answer-summary">
                  <span className="ai-human-input-answer-label">回答</span>
                  <strong className="ai-human-input-answer-value">{answerSummary}</strong>
                </div>
              )}
            </div>
          </div>
        ) : (
          <div className="ai-human-input-pending-head">
            <div className="ai-human-input-pending-topbar">
              <div className="ai-human-input-pending-lead">
                <span className="ai-human-input-pending-mark" aria-hidden="true">
                  <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M21 15a2 2 0 0 1-2 2H8l-5 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2Z" />
                  </svg>
                </span>
                <span className="ai-human-input-eyebrow">{hasOptions ? '需要你选一下' : '需要你补充'}</span>
              </div>
              {hasOptions ? (
                <span className="ai-human-input-meta">
                  {allowMultiple ? `可多选 · ${request.options.length} 个候选` : `${request.options.length} 个候选`}
                </span>
              ) : !request.required ? (
                <span className="ai-human-input-meta">选填</span>
              ) : null}
            </div>
            <h3 className="ai-human-input-question">{request.question}</h3>
            {request.reason ? <p className="ai-human-input-reason">{request.reason}</p> : null}
          </div>
        )}
        <div ref={bodyWrapperRef} className="ai-approval-body-wrapper" aria-hidden={isCollapsed}>
          <div className="ai-approval-body-content">
            {hasOptions ? (
              <div className="ai-human-input-options">
                {request.options.map((option, index) => {
                  const isSelected = selectedIds.includes(option.id);
                  const optionStateClass = isResolved
                    ? isSelected
                      ? ' is-selected is-resolved-choice'
                      : ' is-resolved-unselected'
                    : isSelected
                      ? ' is-selected'
                      : '';
                  return (
                    <button
                      key={option.id}
                      type="button"
                      className={`ai-human-input-option is-interactive${optionStateClass}`}
                      aria-pressed={allowMultiple ? isSelected : undefined}
                      onClick={() => handleChoiceClick({ id: option.id, label: option.label })}
                      disabled={isDisabled}
                    >
                      <span className="ai-human-input-option-index" aria-hidden="true">
                        {isResolved && isSelected ? (
                          <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round">
                            <polyline points="20 6 9 17 4 12" />
                          </svg>
                        ) : (
                          index + 1
                        )}
                      </span>
                      <span className="ai-human-input-option-copy">
                        <strong>{option.label}</strong>
                        {option.description ? <p>{option.description}</p> : null}
                      </span>
                      {isResolved ? (
                        isSelected ? (
                          <span className="ai-human-input-choice-tag">已选</span>
                        ) : (
                          <span className="ai-human-input-choice-spacer" aria-hidden="true" />
                        )
                      ) : isSelected ? (
                        <svg className="ai-human-input-option-arrow is-selected" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                          <polyline points="20 6 9 17 4 12" />
                        </svg>
                      ) : (
                        <svg className="ai-human-input-option-arrow" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                          <polyline points="9 6 15 12 9 18" />
                        </svg>
                      )}
                    </button>
                  );
                })}
                {canType && !isResolved ? (
                  <button
                    type="button"
                    className={`ai-human-input-option ai-human-input-option-manual ai-human-input-manual-trigger${isManualOpen ? ' is-selected' : ''}`}
                    onClick={() => {
                      if (isDisabled) return;
                      setPendingOption(null);
                      setIsManualOpen((open) => {
                        const next = !open;
                        if (next) {
                          didToggleManualRef.current = true;
                          if (!allowMultiple) setSelectedIds([]);
                        }
                        return next;
                      });
                    }}
                    disabled={isDisabled}
                  >
                    <span className="ai-human-input-manual-lead">
                      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <path d="M12 20h9" />
                        <path d="M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z" />
                      </svg>
                      <span className="ai-human-input-manual-copy">手动输入其他做法或要求…</span>
                    </span>
                    <span className="ai-human-input-manual-action">{isManualOpen ? '收起输入' : '展开输入'}</span>
                  </button>
                ) : null}
                {allowMultiple && !isResolved && !isManualOpen ? (
                  <div className="ai-approval-actions ai-human-input-manual-actions">
                    <button
                      className="solid-button ai-human-input-submit"
                      type="button"
                      onClick={submitMultipleChoices}
                      disabled={isDisabled || !hasMultipleChoiceAnswer}
                    >
                      {isSubmitting
                        ? '正在提交…'
                        : selectedIds.length > 0
                          ? `提交已选（${selectedIds.length} 项）`
                          : '提交回答'}
                    </button>
                  </div>
                ) : null}
                {resolvedHasCustomText ? (
                  <div className="ai-human-input-resolved-manual-note">
                    <span className="ai-human-input-resolved-manual-label">手动补充</span>
                    <strong>{answerSummary}</strong>
                  </div>
                ) : null}
              </div>
            ) : isResolved && !isCancelled && answerSummary ? (
              <div className="ai-human-input-resolved-detail-body">
                <div className="ai-human-input-resolved-manual-note">
                  <span className="ai-human-input-resolved-manual-label">提交内容</span>
                  <strong>{answerSummary}</strong>
                </div>
              </div>
            ) : null}
            {pendingOption ? (
              <div className="ai-human-input-switch-warning" role="alert">
                <div><strong>手动输入还没提交</strong><span>改选会清空刚写的内容，确认改为「{pendingOption.label}」吗？</span></div>
                <div>
                  <button className="ghost-button" type="button" onClick={() => setPendingOption(null)} disabled={isSubmitting}>继续手动输入</button>
                  <button className="solid-button" type="button" onClick={confirmPendingOption} disabled={isSubmitting}>改选此项</button>
                </div>
              </div>
            ) : null}
            {canType && isManualOpen && !isResolved ? (
              <div ref={manualPanelRef} className={`ai-human-input-manual-panel${hasOptions ? ' has-options-above' : ''}`}>
                <label className="ai-human-input-manual-field">
                  <span>手动输入</span>
                  <textarea
                    className="text-input"
                    rows={3}
                    value={text}
                    disabled={isDisabled}
                    onChange={(event) => {
                      setText(event.target.value);
                      setPendingOption(null);
                    }}
                    placeholder="告诉 AI 你希望怎么处理，AI 会按你的要求继续。"
                  />
                </label>
                <div className="ai-approval-actions ai-human-input-manual-actions">
                  {hasOptions ? (
                    <button
                      className="ghost-button"
                      type="button"
                      onClick={() => {
                        setIsManualOpen(false);
                        setPendingOption(null);
                      }}
                      disabled={isSubmitting}
                    >
                      取消
                    </button>
                  ) : null}
                  <button
                    className="solid-button ai-human-input-submit"
                    type="button"
                    onClick={submitManual}
                    disabled={isDisabled || !hasManualAnswer}
                  >
                    {isSubmitting ? '正在提交…' : '提交回答'}
                  </button>
                </div>
              </div>
            ) : null}
            {error ? <p className="ai-human-input-error form-error" role="alert">{error}</p> : null}
            {!isResolved && isPending && isLatest && onCancelRun ? (
              <div className="ai-human-input-task-footer">
                <button
                  type="button"
                  className="ghost-button ai-human-input-cancel-run"
                  disabled={isSubmitting || isCancellingRun}
                  aria-busy={isCancellingRun || undefined}
                  onClick={onCancelRun}
                >
                  {isCancellingRun ? '正在取消…' : '取消本次任务'}
                </button>
              </div>
            ) : null}
          </div>
        </div>
      </section>
    </div>
  );
}
