import { QueryClient } from '@tanstack/react-query';
import { queryKeys } from '../api/queryKeys';
import { isApiError } from '../api/request';

export function shouldRetryAppQuery(failureCount: number, error: unknown): boolean {
  // Never waste retry attempts on offline / local network-unavailable errors (status 0).
  if (isApiError(error) && error.status === 0) {
    return false;
  }
  return failureCount < 1;
}

/**
 * Creates the root TanStack Query client configured for Culina's Option A offline PWA:
 * - `queries.networkMode: 'always'` lets uncached queries reach the Service Worker's
 *   family-scoped offline cache (`culina-api-<familyId>`) instead of pausing before fetch.
 * - `mutations.networkMode: 'always'` lets writes fail immediately in `request.ts` with
 *   a clear Chinese offline error instead of silently pausing and replaying on reconnect.
 */
export function createAppQueryClient(): QueryClient {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: {
        networkMode: 'always',
        retry: shouldRetryAppQuery,
        refetchOnWindowFocus: false,
      },
      mutations: {
        networkMode: 'always',
      },
    },
  });
  // Preserve WeakMap pagination header metadata attached to the exact fetched array instances.
  queryClient.setQueryDefaults(queryKeys.mealLogs, { structuralSharing: false });
  queryClient.setQueryDefaults(queryKeys.shoppingList, { structuralSharing: false });
  return queryClient;
}
