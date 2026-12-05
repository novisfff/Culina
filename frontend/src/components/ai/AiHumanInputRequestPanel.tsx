import { useEffect, useState } from 'react';
import type { AiHumanInputRequest, AiHumanInputResponse, AiMessage } from '../../api/types';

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
  return [...selectedLabels, trimmedText].join('；');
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
}: {
  message: AiMessage;
  request: AiHumanInputRequest;
  isLatest: boolean;
  isPending: boolean;
  isCancelled: boolean;
  response?: AiHumanInputResponse | null;
  onResponse?: AiHumanInputResponseSubmit;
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
  const canChoose = request.inputMode === 'choice' || request.inputMode === 'choice_or_text';
  const canType = request.inputMode === 'text' || request.inputMode === 'choice_or_text';
  const manualText = text.trim();
  const hasManualAnswer = manualText.length > 0 || !request.required;
  const isResolved = isCancelled || isAnswered || !isPending;
  const isInteractive = isLatest && isPending && !isResolved && Boolean(onResponse);
  const isDisabled = !isInteractive || isSubmitting;
  const answerSummary = isCancelled ? '' : submittedAnswerSummary || persistedAnswerSummary || (isResolved ? '已提交回答' : '');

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
    if (isManualOpen && manualText.length > 0) {
      setPendingOption(option);
      return;
    }
    submitChoice(option);
  };

  const submitManual = () => {
    if (!hasManualAnswer || isDisabled) return;
    void submitResponse({
      selectedOptionIds: [],
      answerText: manualText,
      summary: buildHumanInputAnswerSummary(request, [], text) || '已提交回答',
    });
  };

  const confirmPendingOption = () => {
    if (!pendingOption) return;
    setText('');
    setIsManualOpen(false);
    submitChoice(pendingOption);
  };

  return (
    <div className={`ai-message-part ai-human-input-request${isResolved ? ' is-resolved' : ''}`}>
      <div className={`ai-approval-panel ai-clarification-surface ${isResolved && !isExpanded ? 'is-collapsed is-human-input-resolved' : 'is-expanded'}${isResolved && !isCancelled ? ' is-answered-surface' : ''}`}>
        {isResolved ? (
          <div className="ai-approval-head-shell ai-human-input-resolved-head">
            <div className="ai-human-input-resolved-left">
              <span
                className={`ai-human-input-resolved-mark${isCancelled ? ' is-cancelled' : ''}`}
                aria-hidden="true"
              >
                {isCancelled ? (
                  <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M18 6 6 18M6 6l12 12" />
                  </svg>
                ) : (
                  <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2.8" strokeLinecap="round" strokeLinejoin="round">
                    <polyline points="20 6 9 17 4 12" />
                  </svg>
                )}
              </span>
              <div className="ai-approval-head-copy">
                <div className="ai-approval-title-row">
                  <h3 className="ai-approval-heading">
                    <button
                      className="ai-approval-head"
                      type="button"
                      aria-expanded={isExpanded}
                      onClick={() => setIsExpanded((current) => !current)}
                    >
                      {request.question}
                    </button>
                  </h3>
                </div>
                {isExpanded && request.reason ? <p>{request.reason}</p> : null}
                {isCancelled ? <p className="ai-human-input-cancelled-summary">这次处理已取消，回答未提交</p> : (
                  <p className="ai-human-input-answer-summary"><span>回答</span><strong>{answerSummary}</strong></p>
                )}
              </div>
            </div>
            <div className="ai-approval-head-actions">
              <span className={`ai-approval-status ${isCancelled ? 'status-cancelled' : 'status-approved'}`}>{isCancelled ? '已取消' : '已提交'}</span>
              <button
                type="button"
                className="ai-human-input-expand-pill"
                aria-expanded={isExpanded}
                onClick={() => setIsExpanded((current) => !current)}
              >
                <span>{isExpanded ? '收起' : '查看选项'}</span>
                <span className={`ai-approval-toggle-icon ${isExpanded ? 'is-expanded' : ''}`} aria-hidden="true">
                  <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><polyline points="6 9 12 15 18 9" /></svg>
                </span>
              </button>
            </div>
          </div>
        ) : (
          <div className="ai-approval-head ai-human-input-pending-head">
            <div className="ai-approval-head-copy">
              <div className="ai-clarification-head-meta">
                <span className="ai-clarification-eyebrow">需要你选一下</span>
                {canChoose && request.options.length > 0 ? (
                  <span className="ai-clarification-count">{request.options.length} 个候选</span>
                ) : null}
              </div>
              <div className="ai-approval-title-row"><h3>{request.question}</h3></div>
              {request.reason ? <p>{request.reason}</p> : null}
            </div>
          </div>
        )}
        <div className="ai-approval-body-wrapper" aria-hidden={isResolved && !isExpanded}>
          <div className="ai-approval-body-content">
            {canChoose && request.options.length > 0 ? (
              <div className="ai-clarification-options">
                {request.options.map((option, index) => {
                  const isSelected = selectedIds.includes(option.id);
                  return (
                    <button
                      key={option.id}
                      type="button"
                      className={`ai-clarification-option is-interactive ${isSelected ? 'is-selected' : ''}`}
                      onClick={() => handleChoiceClick({ id: option.id, label: option.label })}
                      disabled={isDisabled}
                    >
                      <span className="ai-clarification-option-index">{index + 1}</span>
                      <span className="ai-clarification-option-copy">
                        <strong>{option.label}</strong>
                        {option.description ? <p>{option.description}</p> : null}
                      </span>
                      {isSelected ? (
                        <svg className="ai-clarification-option-arrow is-selected" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                          <polyline points="20 6 9 17 4 12" />
                        </svg>
                      ) : (
                        <svg className="ai-clarification-option-arrow" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                          <path d="M5 12h14m-6-6 6 6-6 6" />
                        </svg>
                      )}
                    </button>
                  );
                })}
                {canType ? (
                  <button
                    type="button"
                    className={`ai-clarification-option ai-clarification-option-manual ai-clarification-manual-trigger${isManualOpen ? ' is-selected' : ''}`}
                    onClick={() => {
                      if (isDisabled) return;
                      setPendingOption(null);
                      setIsManualOpen((open) => {
                        const next = !open;
                        if (next) setSelectedIds([]);
                        return next;
                      });
                    }}
                    disabled={isDisabled}
                  >
                    <span className="ai-clarification-manual-copy">手动输入其他做法或要求…</span>
                    <span className="ai-clarification-manual-action">{isManualOpen ? '收起输入' : '+ 展开输入'}</span>
                  </button>
                ) : null}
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
            {canType && isManualOpen ? (
              <div className="ai-human-input-manual-panel">
                <label className="ai-approval-comment-field">
                  <span>手动输入</span>
                  <textarea className="text-input" rows={3} value={text} disabled={isDisabled} onChange={(event) => { setText(event.target.value); setPendingOption(null); }} placeholder="告诉 AI 你希望怎么处理，AI 会按你的要求继续。" />
                </label>
                <div className="ai-approval-actions">
                  {canChoose && request.options.length > 0 ? (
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
                  <button className="solid-button ai-human-input-submit" type="button" onClick={submitManual} disabled={isDisabled || !hasManualAnswer}>{isSubmitting ? '正在提交…' : '提交回答'}</button>
                </div>
              </div>
            ) : null}
            {error ? <p className="form-error" role="alert">{error}</p> : null}
          </div>
        </div>
      </div>
    </div>
  );
}
