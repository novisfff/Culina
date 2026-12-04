import React from 'react';
import ReactDOM from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import App from './App';
import { queryKeys } from './api/queryKeys';
import { AppErrorBoundary } from './app/AppErrorBoundary';
import { AuthProvider } from './auth/AuthContext';
import { initServiceWorkerBridge } from './lib/serviceWorkerBridge';
// Load foundation.css first so its canonical `@layer reset, tokens, primitives, ...`
// declaration is always registered before primitives/shell/responsive stylesheets evaluate.
const initialStyles = import.meta.env.VITE_LEGACY_GLOBAL_STYLES === '1'
  ? import('./styles.css')
  : import('./styles/foundation.css').then(() => Promise.all([
      import('./styles/primitives.css'),
      import('./styles/route-shell.css'),
    ]));

function resetInitialScrollPosition() {
  window.requestAnimationFrame(() => {
    window.scrollTo({ top: 0, left: 0, behavior: 'auto' });
    document.scrollingElement?.scrollTo({ top: 0, left: 0, behavior: 'auto' });
  });
}

if ('scrollRestoration' in window.history) {
  window.history.scrollRestoration = 'manual';
}

resetInitialScrollPosition();
window.addEventListener('pageshow', resetInitialScrollPosition, { once: true });

if ('serviceWorker' in navigator) {
  initServiceWorkerBridge();
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch(() => {
      // Ignore registration failures in local preview environments.
    });
  });
}

async function bootstrap() {
  await initialStyles;
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: {
        retry: 1,
        refetchOnWindowFocus: false,
      },
    },
  });
  // Preserve WeakMap pagination header metadata attached to the exact fetched array instances.
  queryClient.setQueryDefaults(queryKeys.mealLogs, { structuralSharing: false });
  queryClient.setQueryDefaults(queryKeys.shoppingList, { structuralSharing: false });
  ReactDOM.createRoot(document.getElementById('root')!).render(
    <React.StrictMode>
      <QueryClientProvider client={queryClient}>
        <AppErrorBoundary scope="root">
          <AuthProvider>
            <App />
          </AuthProvider>
        </AppErrorBoundary>
      </QueryClientProvider>
    </React.StrictMode>,
  );
}

void bootstrap();
