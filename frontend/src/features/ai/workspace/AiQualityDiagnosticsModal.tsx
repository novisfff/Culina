import type { AiQualityMetrics } from '../../../api/types';
import { WorkspaceModal, WorkspaceOverlayFrame } from '../../../components/ui-kit';
import { AiQualityDiagnosticsCard } from './AiQualityDiagnosticsCard';

type AiQualityDiagnosticsModalProps = {
  metrics?: AiQualityMetrics | null;
  isLoading: boolean;
  isError: boolean;
  aiStatusLabel?: string;
  isAiUnavailable?: boolean;
  supportsVision?: boolean;
  supportsVoice?: boolean;
  autoExecutionEnabled?: boolean;
  autoExecutionLoading?: boolean;
  autoExecutionIsError?: boolean;
  autoExecutionLoadError?: string;
  autoExecutionUpdating?: boolean;
  autoExecutionError?: string;
  onToggleAutoExecution?: (nextEnabled: boolean) => void;
  onRetryAutoExecution?: () => void;
  onOpenMemories?: () => void;
  onRetry: () => void;
  onClose: () => void;
};

export function AiQualityDiagnosticsModal({
  metrics,
  isLoading,
  isError,
  aiStatusLabel,
  isAiUnavailable,
  supportsVision,
  supportsVoice,
  autoExecutionEnabled,
  autoExecutionLoading = false,
  autoExecutionIsError = false,
  autoExecutionLoadError = '',
  autoExecutionUpdating = false,
  autoExecutionError = '',
  onToggleAutoExecution,
  onRetryAutoExecution,
  onOpenMemories,
  onRetry,
  onClose,
}: AiQualityDiagnosticsModalProps) {
  const isPreferenceReady = typeof autoExecutionEnabled === 'boolean' && !autoExecutionIsError;
  const resolvedChecked = isPreferenceReady ? autoExecutionEnabled : false;
  const effectiveAutoExecError = autoExecutionIsError
    ? (autoExecutionLoadError || '无法读取自动执行设置，请重试')
    : autoExecutionError;
  const switchLabel = autoExecutionUpdating
    ? '保存中…'
    : autoExecutionLoading
      ? '读取中…'
      : autoExecutionIsError || typeof autoExecutionEnabled !== 'boolean'
        ? '读取失败'
        : (autoExecutionEnabled ? '已开启' : '已关闭');

  return (
    <WorkspaceOverlayFrame rootClassName="ai-quality-modal-root" onClose={onClose}>
      <WorkspaceModal
        title="AI 使用情况"
        eyebrow="小灶厨房助手"
        description="查看服务状态、管理自动执行偏好与近期协助家庭安排的概况。"
        closeLabel="关闭"
        closeAriaLabel="关闭 AI 使用情况"
        className="ai-quality-modal"
        onClose={onClose}
      >
        {onToggleAutoExecution ? (
          <section className="ai-auto-exec-pref-card" aria-label="低风险操作自动执行设置">
            <div className="ai-auto-exec-pref-copy">
              <strong id="ai-auto-exec-pref-label">低风险操作自动执行</strong>
              <p id="ai-auto-exec-pref-desc">
                开启后，明确的收藏、评分、简单记录/计划与购物清单变更将直接执行并在 1 小时内可撤销；关闭后改为每次先确认。
              </p>
              {effectiveAutoExecError ? (
                <div className="ai-auto-exec-pref-error-row">
                  <p className="ai-auto-exec-pref-error" role="alert">
                    {effectiveAutoExecError}
                  </p>
                  {autoExecutionIsError && onRetryAutoExecution ? (
                    <button
                      type="button"
                      className="ai-auto-exec-pref-retry"
                      onClick={onRetryAutoExecution}
                    >
                      重试
                    </button>
                  ) : null}
                </div>
              ) : null}
            </div>
            <button
              type="button"
              role="switch"
              className={`ai-auto-exec-switch${resolvedChecked ? ' is-on' : ''}`}
              aria-checked={resolvedChecked}
              aria-labelledby="ai-auto-exec-pref-label"
              aria-describedby="ai-auto-exec-pref-desc"
              aria-busy={autoExecutionUpdating || autoExecutionLoading || undefined}
              disabled={autoExecutionLoading || autoExecutionUpdating || !isPreferenceReady}
              onClick={() => {
                if (!isPreferenceReady) return;
                onToggleAutoExecution(!autoExecutionEnabled);
              }}
            >
              <span className="ai-auto-exec-switch-track" aria-hidden="true">
                <span className="ai-auto-exec-switch-thumb" />
              </span>
              <span className="ai-auto-exec-switch-text">
                {switchLabel}
              </span>
            </button>
          </section>
        ) : null}
        <AiQualityDiagnosticsCard
          metrics={metrics}
          isLoading={isLoading}
          isError={isError}
          aiStatusLabel={aiStatusLabel}
          isAiUnavailable={isAiUnavailable}
          supportsVision={supportsVision}
          supportsVoice={supportsVoice}
          onOpenMemories={onOpenMemories ? () => {
            onClose();
            onOpenMemories();
          } : undefined}
          onRetry={onRetry}
        />
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  );
}
