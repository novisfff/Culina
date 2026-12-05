import type { AiQualityMetrics } from '../../api/types';
import { WorkspaceModal, WorkspaceOverlayFrame } from '../ui-kit';
import { AiQualityDiagnosticsCard } from './AiQualityDiagnosticsCard';

type AiQualityDiagnosticsModalProps = {
  metrics?: AiQualityMetrics | null;
  isLoading: boolean;
  isError: boolean;
  aiStatusLabel?: string;
  isAiUnavailable?: boolean;
  supportsVision?: boolean;
  supportsVoice?: boolean;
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
  onOpenMemories,
  onRetry,
  onClose,
}: AiQualityDiagnosticsModalProps) {
  return (
    <WorkspaceOverlayFrame rootClassName="ai-quality-modal-root" onClose={onClose}>
      <WorkspaceModal
        title="AI 使用情况"
        eyebrow="小灶厨房助手"
        description="查看服务状态与近期协助家庭安排的概况。"
        closeLabel="关闭"
        closeAriaLabel="关闭 AI 使用情况"
        className="ai-quality-modal"
        onClose={onClose}
      >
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
