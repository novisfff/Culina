const API_CACHE_PREFIX = 'culina-api-';
const META_CACHE_NAME = 'culina-sw-meta';
const FAMILY_SCOPE_META_URL = '/__culina_sw_family_scope__';

let currentFamilyId: string | null = null;
let bridgeInitialized = false;
let controllerChangeHandler: (() => void) | null = null;

function normalizeFamilyId(value: string | null | undefined): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function getSafeCaches(): CacheStorage | null {
  if (typeof globalThis === 'undefined') return null;
  try {
    return 'caches' in globalThis && globalThis.caches ? globalThis.caches : null;
  } catch {
    return null;
  }
}

function getSafeServiceWorkerContainer(): ServiceWorkerContainer | null {
  if (typeof navigator === 'undefined') return null;
  try {
    return 'serviceWorker' in navigator && navigator.serviceWorker ? navigator.serviceWorker : null;
  } catch {
    return null;
  }
}

async function postToServiceWorker(message: Record<string, unknown>): Promise<void> {
  const swContainer = getSafeServiceWorkerContainer();
  if (!swContainer) return;

  const target = swContainer.controller;
  if (target) {
    try {
      target.postMessage(message);
    } catch {
      // Ignore postMessage failures when SW is terminating.
    }
    return;
  }

  try {
    if (typeof swContainer.getRegistration === 'function') {
      const registration = await swContainer.getRegistration();
      const worker = registration?.active ?? registration?.waiting ?? registration?.installing;
      worker?.postMessage(message);
    }
  } catch {
    // Ignore registration lookup failures in restricted environments.
  }
}

async function deleteWindowCachesMatching(predicate: (cacheName: string) => boolean): Promise<void> {
  const cacheStorage = getSafeCaches();
  if (!cacheStorage) return;
  try {
    const keys = await cacheStorage.keys();
    await Promise.all(
      keys
        .filter(predicate)
        .map((key) => cacheStorage.delete(key).catch(() => false)),
    );
  } catch {
    // Ignore CacheStorage access errors (e.g. private mode / opaque origin).
  }
}

async function deleteStoredFamilyScopeMeta(): Promise<void> {
  const cacheStorage = getSafeCaches();
  if (!cacheStorage) return;
  try {
    const metaCache = await cacheStorage.open(META_CACHE_NAME);
    await metaCache.delete(FAMILY_SCOPE_META_URL);
  } catch {
    // Ignore CacheStorage access errors.
  }
}

/**
 * Dual-layer family scope sync: informs the active Service Worker AND directly purges
 * any other family's `culina-api-*` caches from `window.caches` so family isolation
 * holds even before a Service Worker controls the page.
 */
export async function syncServiceWorkerFamilyScope(familyId: string | null): Promise<void> {
  const normalized = normalizeFamilyId(familyId);
  currentFamilyId = normalized;
  if (normalized === null) {
    await clearServiceWorkerApiCaches();
    return;
  }
  const keepCacheName = `${API_CACHE_PREFIX}${normalized}`;
  await Promise.all([
    postToServiceWorker({ type: 'SET_FAMILY_SCOPE', familyId: normalized }),
    deleteWindowCachesMatching((key) => key.startsWith(API_CACHE_PREFIX) && key !== keepCacheName),
  ]);
}

/**
 * Dual-layer API cache purge: notifies the Service Worker AND directly deletes all
 * `culina-api-*` caches plus the SW family-scope metadata entry from `window.caches`.
 */
export async function clearServiceWorkerApiCaches(): Promise<void> {
  currentFamilyId = null;
  await Promise.all([
    postToServiceWorker({ type: 'CLEAR_API_CACHE' }),
    deleteStoredFamilyScopeMeta(),
    deleteWindowCachesMatching((key) => key.startsWith(API_CACHE_PREFIX)),
  ]);
}

export function initServiceWorkerBridge(): void {
  if (bridgeInitialized) return;
  const swContainer = getSafeServiceWorkerContainer();
  if (!swContainer || typeof swContainer.addEventListener !== 'function') return;

  bridgeInitialized = true;
  controllerChangeHandler = () => {
    if (currentFamilyId) {
      void postToServiceWorker({ type: 'SET_FAMILY_SCOPE', familyId: currentFamilyId });
    } else {
      void postToServiceWorker({ type: 'CLEAR_API_CACHE' });
    }
  };
  swContainer.addEventListener('controllerchange', controllerChangeHandler);
}

export function resetServiceWorkerBridgeForTests(): void {
  const swContainer = getSafeServiceWorkerContainer();
  if (swContainer && controllerChangeHandler && typeof swContainer.removeEventListener === 'function') {
    swContainer.removeEventListener('controllerchange', controllerChangeHandler);
  }
  controllerChangeHandler = null;
  bridgeInitialized = false;
  currentFamilyId = null;
}
