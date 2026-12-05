import { lazy } from 'react';

export const loadAiMarkdown = () => import('./AiMarkdownEntry');
export const loadAiApproval = () => import('./AiApprovalEntry');
export const loadAiHumanInput = () => import('./AiHumanInputEntry');
export const loadAiDebug = () => import('./AiDebugEntry');
export const LazyAiMarkdownMessage = lazy(loadAiMarkdown);
export const secondaryEntryLoaders = [loadAiMarkdown, loadAiApproval, loadAiHumanInput, loadAiDebug] as const;
