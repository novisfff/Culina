import { createRouteEntryLoader } from './routeEntryLoader';
export const loadAiWorkspace = createRouteEntryLoader(
  'ai',
  () => Promise.all([import('../../styles/05-workspace-overlays.css'), import('../../features/ai/ai-route.css')]),
  () => import('../../features/ai/workspace/AiWorkspace').then((module) => ({ default: module.AiWorkspace })),
);
