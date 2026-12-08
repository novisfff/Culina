import { lazy } from 'react';
import { FamilyMemoriesModal } from '../../family-memories/FamilyMemoriesModal';
import { AiDebugHost } from '../debug/AiDebugHost';
import { loadAiDebug } from '../entries';
import { AiRecentRevertibleBar } from '../revert/AiRecentRevertibleBar';
import { AiOperationRevertProvider } from '../revert/useAiOperationRevert';
import { AiResultCardReplacementProvider } from '../timeline/AiConversationThread';
import { AiDeleteConversationDialog } from './AiDeleteConversationDialog';
import { AiDesktopWorkspaceView } from './AiDesktopWorkspaceView';
import { AiMobilePage } from './AiMobilePage';
import { AiQualityDiagnosticsModal } from './AiQualityDiagnosticsModal';
import { AiRecommendationPlanDialog } from './AiRecommendationPlanDialog';
import { AiWorkspaceShell } from './AiWorkspaceShell';
import { useAiWorkspaceController, type AiWorkspaceProps } from './useAiWorkspaceController';

const LazyAiDebugEntry = lazy(loadAiDebug);

export function AiWorkspace(props: AiWorkspaceProps) {
  const controller = useAiWorkspaceController(props);

  const revertBar = controller.revertibleBar ? (
    <AiRecentRevertibleBar
      conversationId={controller.revertibleBar.conversationId}
      items={controller.revertibleBar.items}
      serverNow={controller.revertibleBar.serverNow}
      onResultCard={controller.revertibleBar.onResultCard}
      compact={controller.effectiveIsPhoneViewport}
    />
  ) : null;

  return (
    <AiWorkspaceShell>
      <AiResultCardReplacementProvider onResultCard={controller.onResultCardReplacement}>
        <AiOperationRevertProvider>
          <main className={`ai-workspace-shell ${controller.isSidebarCollapsed ? 'is-collapsed' : ''}`}>
            {controller.planFeedback && (
              <div
                className={`ai-plan-feedback tone-${controller.planFeedback.tone}`}
                role={controller.planFeedback.tone === 'danger' ? 'alert' : 'status'}
              >
                <span>{controller.planFeedback.message}</span>
                <button type="button" aria-label="关闭提示" onClick={controller.clearPlanFeedback}>×</button>
              </div>
            )}

            <AiRecommendationPlanDialog
              request={controller.recommendationDialog.request}
              isSubmitting={controller.recommendationDialog.isSubmitting}
              onClose={controller.recommendationDialog.onClose}
              onSubmit={controller.recommendationDialog.onSubmit}
            />

            {controller.deleteDialog.conversation && (
              <AiDeleteConversationDialog
                conversation={controller.deleteDialog.conversation}
                isDeleting={controller.deleteDialog.isDeleting}
                onCancel={controller.deleteDialog.onCancel}
                onConfirm={controller.deleteDialog.onConfirm}
              />
            )}

            {controller.effectiveIsPhoneViewport ? (
              <AiMobilePage
                history={controller.historySlice}
                thread={controller.threadSlice}
                composer={controller.mobileComposerSlice}
                status={controller.mobileStatusSlice}
                isMobileHistoryOpen={controller.mobileChrome.isMobileHistoryOpen}
                onBackHome={controller.mobileChrome.onBackHome}
                onOpenMobileHistory={controller.mobileChrome.onOpenMobileHistory}
                onCloseMobileHistory={controller.mobileChrome.onCloseMobileHistory}
                revertBar={revertBar}
              />
            ) : (
              <AiDesktopWorkspaceView
                history={controller.historySlice}
                thread={controller.threadSlice}
                composer={controller.desktopComposerSlice}
                status={controller.desktopStatusSlice}
                revertBar={revertBar}
                isSidebarCollapsed={controller.isSidebarCollapsed}
                onToggleSidebar={controller.toggleSidebar}
                headerTitle={controller.desktopHeaderTitle}
                headerSharedOwner={controller.desktopHeaderSharedOwner}
              />
            )}

            {controller.qualityModal.open && (
              <AiQualityDiagnosticsModal
                metrics={controller.qualityModal.metrics}
                isLoading={controller.qualityModal.isLoading}
                isError={controller.qualityModal.isError}
                aiStatusLabel={controller.qualityModal.aiStatusLabel}
                isAiUnavailable={controller.qualityModal.isAiUnavailable}
                supportsVision={controller.qualityModal.supportsVision}
                supportsVoice={controller.qualityModal.supportsVoice}
                autoExecutionEnabled={controller.qualityModal.autoExecutionEnabled}
                autoExecutionLoading={controller.qualityModal.autoExecutionLoading}
                autoExecutionIsError={controller.qualityModal.autoExecutionIsError}
                autoExecutionLoadError={controller.qualityModal.autoExecutionLoadError}
                autoExecutionUpdating={controller.qualityModal.autoExecutionUpdating}
                autoExecutionError={controller.qualityModal.autoExecutionError}
                onToggleAutoExecution={controller.qualityModal.onToggleAutoExecution}
                onRetryAutoExecution={controller.qualityModal.onRetryAutoExecution}
                onOpenMemories={controller.qualityModal.onOpenMemories}
                onRetry={controller.qualityModal.onRetry}
                onClose={controller.qualityModal.onClose}
              />
            )}

            <FamilyMemoriesModal
              open={controller.memoriesModal.open}
              familyId={controller.memoriesModal.familyId}
              onClose={controller.memoriesModal.onClose}
            />

            <AiDebugHost open={controller.debugDrawer.open}>
              <LazyAiDebugEntry
                runId={controller.debugDrawer.runId}
                familyId={controller.debugDrawer.familyId}
                open={controller.debugDrawer.open}
                reasoningEntries={controller.debugDrawer.reasoningEntries}
                onClose={controller.debugDrawer.onClose}
              />
            </AiDebugHost>
          </main>
        </AiOperationRevertProvider>
      </AiResultCardReplacementProvider>
    </AiWorkspaceShell>
  );
}
