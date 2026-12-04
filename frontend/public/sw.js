/* Culina Service Worker — Option A (Strict Auth Boundary) Offline Kitchen PWA */

// Stamped with the manifest content hash in dist/sw.js at build time so browser
// byte-comparison triggers SW updates whenever core shell assets change.
const SW_BUILD_VERSION = '__CULINA_SW_VERSION__';
const SHELL_CACHE_PREFIX = 'culina-shell-';
const API_CACHE_PREFIX = 'culina-api-';
const META_CACHE_NAME = 'culina-sw-meta';
const FAMILY_SCOPE_META_URL = '/__culina_sw_family_scope__';
const SHELL_NAME_META_URL = '/__culina_sw_shell_name__';
const MANIFEST_URL = '/sw-precache-manifest.json';

const CORE_PUBLIC_SHELL_PATHS = new Set([
  '/',
  '/index.html',
  '/manifest.webmanifest',
  '/favicon.ico',
  '/favicon-16.png',
  '/favicon-32.png',
  '/apple-touch-icon.png',
  '/icon-192.png',
  '/icon-512.png',
  '/icon-maskable-192.png',
  '/icon-maskable-512.png',
]);

let memoryFamilyId = undefined;
let memoryShellCacheName = null;
let scopeEpoch = 0;
let scopeMutationQueue = Promise.resolve();

function normalizeFamilyId(value) {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function isCacheableApiPath(pathname) {
  if (pathname === '/api/shopping-list') return true;
  if (pathname === '/api/recipes') return true;
  if (pathname === '/api/inventory/overview') return true;
  if (pathname === '/api/food-plan') return true;
  // Single recipe detail GET /api/recipes/:id (reject nested action paths or auth routes).
  if (/^\/api\/recipes\/[^/]+$/.test(pathname)) return true;
  return false;
}

function buildHeaderlessCacheKey(href) {
  return new Request(href, { method: 'GET' });
}

function enqueueScopeMutation(task) {
  const next = scopeMutationQueue.then(task, task);
  scopeMutationQueue = next.catch(() => undefined);
  return next;
}

async function persistMetaValue(metaUrl, payload) {
  try {
    const cache = await caches.open(META_CACHE_NAME);
    if (payload === null) {
      await cache.delete(metaUrl);
      return;
    }
    await cache.put(
      metaUrl,
      new Response(JSON.stringify(payload), {
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  } catch {
    // Ignore storage write errors in restricted browser modes.
  }
}

async function readMetaValue(metaUrl) {
  try {
    const cache = await caches.open(META_CACHE_NAME);
    const response = await cache.match(metaUrl);
    if (!response) return null;
    return await response.json();
  } catch {
    return null;
  }
}

async function getActiveFamilyScope() {
  // Wait for any queued SET_FAMILY_SCOPE / CLEAR_API_CACHE / purge to finish first.
  await scopeMutationQueue;
  if (memoryFamilyId !== undefined) {
    return { familyId: memoryFamilyId, epoch: scopeEpoch };
  }
  const readEpoch = scopeEpoch;
  const stored = await readMetaValue(FAMILY_SCOPE_META_URL);
  // Guard against a concurrent SET_FAMILY_SCOPE or CLEAR_API_CACHE that ran during the async read.
  if (scopeEpoch === readEpoch && memoryFamilyId === undefined) {
    memoryFamilyId = normalizeFamilyId(stored && stored.familyId);
  }
  return { familyId: memoryFamilyId === undefined ? null : memoryFamilyId, epoch: scopeEpoch };
}

async function deleteApiCachesMatching(predicate) {
  try {
    const keys = await caches.keys();
    await Promise.all(
      keys
        .filter((key) => key.startsWith(API_CACHE_PREFIX) && predicate(key))
        .map((key) => caches.delete(key)),
    );
  } catch {
    // Ignore cache cleanup errors.
  }
}

function purgeAllApiCaches(expectedEpoch) {
  return enqueueScopeMutation(async () => {
    if (expectedEpoch !== undefined && scopeEpoch !== expectedEpoch) {
      return;
    }
    scopeEpoch += 1;
    memoryFamilyId = null;
    await persistMetaValue(FAMILY_SCOPE_META_URL, null);
    await deleteApiCachesMatching(() => true);
  });
}

function setActiveFamilyId(familyId) {
  const normalized = normalizeFamilyId(familyId);
  if (normalized === null) {
    return purgeAllApiCaches();
  }
  return enqueueScopeMutation(async () => {
    scopeEpoch += 1;
    memoryFamilyId = normalized;
    const keepCacheName = `${API_CACHE_PREFIX}${normalized}`;
    await persistMetaValue(FAMILY_SCOPE_META_URL, { familyId: normalized });
    await deleteApiCachesMatching((key) => key !== keepCacheName);
  });
}

function writeApiCacheIfCurrent(familyId, expectedEpoch, cacheKey, response) {
  return enqueueScopeMutation(async () => {
    if (!familyId || scopeEpoch !== expectedEpoch || memoryFamilyId !== familyId) {
      return;
    }
    try {
      const cache = await caches.open(`${API_CACHE_PREFIX}${familyId}`);
      await cache.put(cacheKey, response);
    } catch {
      // Ignore quota / private-mode storage errors.
    }
  });
}

async function getActiveShellCacheName() {
  if (memoryShellCacheName) {
    return memoryShellCacheName;
  }
  const stored = await readMetaValue(SHELL_NAME_META_URL);
  if (stored && typeof stored.cacheName === 'string' && stored.cacheName.startsWith(SHELL_CACHE_PREFIX)) {
    memoryShellCacheName = stored.cacheName;
    return memoryShellCacheName;
  }
  try {
    const keys = await caches.keys();
    const match = keys.find((key) => key.startsWith(SHELL_CACHE_PREFIX));
    if (match) {
      memoryShellCacheName = match;
      return match;
    }
  } catch {
    // Ignore cache enumeration errors.
  }
  return null;
}

async function precacheShell() {
  try {
    const response = await fetch(MANIFEST_URL, { cache: 'no-store' });
    if (!response.ok) return null;
    const manifest = await response.json();
    const manifestVersion = manifest && typeof manifest.version === 'string' ? manifest.version.trim() : '';
    const version = manifestVersion || (SW_BUILD_VERSION !== '__CULINA_SW_VERSION__' ? SW_BUILD_VERSION : '');
    const assets = Array.isArray(manifest && manifest.assets)
      ? manifest.assets.filter((item) => typeof item === 'string' && item.startsWith('/'))
      : [];

    if (!version || version === 'dev' || assets.length === 0) {
      return null;
    }

    const cacheName = `${SHELL_CACHE_PREFIX}${version}`;
    const cache = await caches.open(cacheName);
    await Promise.all(
      assets.map(async (assetUrl) => {
        try {
          const assetResponse = await fetch(assetUrl, { cache: 'reload' });
          if (assetResponse.status === 200 && assetResponse.type === 'basic') {
            await cache.put(buildHeaderlessCacheKey(new URL(assetUrl, self.location.origin).href), assetResponse);
          }
        } catch {
          // Best-effort per asset so a single optional icon never blocks install.
        }
      }),
    );

    memoryShellCacheName = cacheName;
    await persistMetaValue(SHELL_NAME_META_URL, { cacheName });
    return cacheName;
  } catch {
    return null;
  }
}

async function cleanupOldCaches() {
  const activeShell = await getActiveShellCacheName();
  const { familyId: activeFamilyId } = await getActiveFamilyScope();
  const activeApiCache = activeFamilyId ? `${API_CACHE_PREFIX}${activeFamilyId}` : null;
  try {
    const keys = await caches.keys();
    await Promise.all(
      keys
        .filter((key) => {
          if (key.startsWith(SHELL_CACHE_PREFIX)) {
            return activeShell !== null && key !== activeShell;
          }
          if (key.startsWith(API_CACHE_PREFIX)) {
            return activeApiCache === null || key !== activeApiCache;
          }
          return false;
        })
        .map((key) => caches.delete(key)),
    );
  } catch {
    // Ignore cleanup errors.
  }
}

async function matchShellCache(urlString) {
  const shellCacheName = await getActiveShellCacheName();
  if (!shellCacheName) return undefined;
  try {
    const cache = await caches.open(shellCacheName);
    return await cache.match(buildHeaderlessCacheKey(urlString));
  } catch {
    return undefined;
  }
}

async function handleNavigateRequest(request) {
  try {
    return await fetch(request);
  } catch (error) {
    const indexUrl = new URL('/index.html', self.location.origin).href;
    const rootUrl = new URL('/', self.location.origin).href;
    const cached = (await matchShellCache(indexUrl)) || (await matchShellCache(rootUrl));
    if (cached) {
      return cached;
    }
    throw error;
  }
}

async function handleHashedAssetRequest(request, url) {
  const cached = await matchShellCache(url.href);
  if (cached) {
    return cached;
  }
  const response = await fetch(request);
  if (response.status === 200 && response.type === 'basic') {
    const shellCacheName = await getActiveShellCacheName();
    if (shellCacheName) {
      try {
        const cache = await caches.open(shellCacheName);
        await cache.put(buildHeaderlessCacheKey(url.href), response.clone());
      } catch {
        // Ignore quota / storage errors.
      }
    }
  }
  return response;
}

async function handleCorePublicShellRequest(request, url) {
  try {
    const response = await fetch(request);
    if (response.status === 200 && response.type === 'basic') {
      const shellCacheName = await getActiveShellCacheName();
      if (shellCacheName) {
        try {
          const cache = await caches.open(shellCacheName);
          await cache.put(buildHeaderlessCacheKey(url.href), response.clone());
        } catch {
          // Ignore storage errors.
        }
      }
    }
    return response;
  } catch (error) {
    const cached = await matchShellCache(url.href);
    if (cached) {
      return cached;
    }
    throw error;
  }
}

async function handleAllowlistedApiRequest(request, url) {
  const cacheKey = buildHeaderlessCacheKey(url.href);
  // Capture pre-flight family scope & epoch so a slow response from Family A can never
  // poison Family B's cache or overwrite a newer session after SET_FAMILY_SCOPE/CLEAR_API_CACHE.
  const { familyId: startFamilyId, epoch: startEpoch } = await getActiveFamilyScope();
  try {
    const response = await fetch(request);
    if (response.status === 401 || response.status === 403) {
      // Only purge if no newer session/scope epoch has already superseded this pre-flight request.
      await purgeAllApiCaches(startEpoch);
      return response;
    }
    if (response.status === 200 && response.type === 'basic' && startFamilyId) {
      await writeApiCacheIfCurrent(startFamilyId, startEpoch, cacheKey, response.clone());
    }
    return response;
  } catch (error) {
    const { familyId: currentFamilyId, epoch: currentEpoch } = await getActiveFamilyScope();
    if (currentFamilyId && currentFamilyId === startFamilyId && currentEpoch === startEpoch) {
      try {
        const cache = await caches.open(`${API_CACHE_PREFIX}${currentFamilyId}`);
        const cached = await cache.match(cacheKey);
        if (cached) {
          return cached;
        }
      } catch {
        // Ignore cache read errors and surface original network failure.
      }
    }
    throw error;
  }
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    precacheShell().then(() => self.skipWaiting()),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    cleanupOldCaches().then(() => self.clients.claim()),
  );
});

self.addEventListener('message', (event) => {
  const data = event.data;
  if (!data || typeof data !== 'object') return;
  const replyPort = event.ports && event.ports[0];

  if (data.type === 'SET_FAMILY_SCOPE') {
    event.waitUntil(
      setActiveFamilyId(data.familyId).finally(() => {
        if (replyPort) replyPort.postMessage({ ok: true });
      }),
    );
    return;
  }

  if (data.type === 'CLEAR_API_CACHE') {
    event.waitUntil(
      purgeAllApiCaches().finally(() => {
        if (replyPort) replyPort.postMessage({ ok: true });
      }),
    );
  }
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') {
    return;
  }

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) {
    return;
  }

  if (url.pathname === '/sw.js' || url.pathname === MANIFEST_URL) {
    return;
  }

  if (request.mode === 'navigate') {
    event.respondWith(handleNavigateRequest(request));
    return;
  }

  if (url.pathname.startsWith('/assets/')) {
    event.respondWith(handleHashedAssetRequest(request, url));
    return;
  }

  if (CORE_PUBLIC_SHELL_PATHS.has(url.pathname)) {
    event.respondWith(handleCorePublicShellRequest(request, url));
    return;
  }

  if (url.pathname.startsWith('/api/')) {
    if (isCacheableApiPath(url.pathname)) {
      event.respondWith(handleAllowlistedApiRequest(request, url));
    }
  }
});
