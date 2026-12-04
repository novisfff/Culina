// @vitest-environment node
import { readFileSync } from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { describe, expect, it, vi } from 'vitest';

const SW_PATH = path.resolve(__dirname, '../../public/sw.js');
const SW_SOURCE = readFileSync(SW_PATH, 'utf8');

class MemoryCache {
  entries = new Map<string, { request: Request; response: Response }>();

  private keyFor(request: RequestInfo | URL): string {
    if (typeof request === 'string') {
      return new URL(request, 'https://culina.local').href;
    }
    if (request instanceof URL) {
      return request.href;
    }
    return new URL(request.url, 'https://culina.local').href;
  }

  async put(request: RequestInfo | URL, response: Response): Promise<void> {
    const req = request instanceof Request ? request : new Request(this.keyFor(request));
    this.entries.set(this.keyFor(request), { request: req, response });
  }

  async match(request: RequestInfo | URL): Promise<Response | undefined> {
    const hit = this.entries.get(this.keyFor(request));
    return hit ? hit.response.clone() : undefined;
  }

  async delete(request: RequestInfo | URL): Promise<boolean> {
    return this.entries.delete(this.keyFor(request));
  }
}

class MemoryCacheStorage {
  stores = new Map<string, MemoryCache>();

  async open(name: string): Promise<MemoryCache> {
    let store = this.stores.get(name);
    if (!store) {
      store = new MemoryCache();
      this.stores.set(name, store);
    }
    return store;
  }

  async keys(): Promise<string[]> {
    return Array.from(this.stores.keys());
  }

  async delete(name: string): Promise<boolean> {
    return this.stores.delete(name);
  }
}

function makeBasicResponse(
  body: BodyInit | null,
  init: ResponseInit = { status: 200 },
): Response {
  const response = new Response(body, init);
  Object.defineProperty(response, 'type', { value: 'basic', configurable: true });
  const originalClone = response.clone.bind(response);
  response.clone = () => {
    const cloned = originalClone();
    Object.defineProperty(cloned, 'type', { value: 'basic', configurable: true });
    return cloned;
  };
  return response;
}

function bootServiceWorker(
  fetchImpl: (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>,
  existingCaches?: MemoryCacheStorage,
) {
  const caches = existingCaches ?? new MemoryCacheStorage();
  const listeners = new Map<string, Array<(event: unknown) => void>>();
  const skipWaiting = vi.fn(async () => undefined);
  const claim = vi.fn(async () => undefined);

  const selfScope = {
    location: { origin: 'https://culina.local' },
    skipWaiting,
    clients: { claim },
    addEventListener(type: string, handler: (event: unknown) => void) {
      const list = listeners.get(type) ?? [];
      list.push(handler);
      listeners.set(type, list);
    },
  };

  const sandbox = {
    self: selfScope,
    caches,
    fetch: vi.fn(fetchImpl),
    Request,
    Response,
    Headers,
    URL,
    Promise,
    Set,
    Map,
    Array,
    JSON,
    Object,
    String,
  };

  vm.runInNewContext(SW_SOURCE, sandbox, { filename: 'public/sw.js' });

  async function dispatchLifecycle(type: 'install' | 'activate') {
    const pending: Promise<unknown>[] = [];
    for (const handler of listeners.get(type) ?? []) {
      handler({
        waitUntil(promise: Promise<unknown>) {
          pending.push(promise);
        },
      });
    }
    await Promise.all(pending);
  }

  async function dispatchMessage(data: unknown) {
    const pending: Promise<unknown>[] = [];
    const replies: unknown[] = [];
    for (const handler of listeners.get('message') ?? []) {
      handler({
        data,
        ports: [{ postMessage: (msg: unknown) => replies.push(msg) }],
        waitUntil(promise: Promise<unknown>) {
          pending.push(promise);
        },
      });
    }
    await Promise.all(pending);
    return replies;
  }

  function dispatchFetch(request: Request): { intercepted: boolean; responsePromise?: Promise<Response> } {
    let responsePromise: Promise<Response> | undefined;
    for (const handler of listeners.get('fetch') ?? []) {
      handler({
        request,
        respondWith(promise: Promise<Response>) {
          responsePromise = promise;
        },
      });
    }
    return {
      intercepted: responsePromise !== undefined,
      responsePromise,
    };
  }

  return {
    caches,
    fetch: sandbox.fetch,
    skipWaiting,
    claim,
    dispatchLifecycle,
    dispatchMessage,
    dispatchFetch,
  };
}

describe('public/sw.js (Option A offline kitchen PWA)', () => {
  it('precaches versioned shell manifest, cleans old shell caches, and serves navigate offline fallback', async () => {
    const cacheStorage = new MemoryCacheStorage();
    await cacheStorage.open('culina-shell-old123');
    await cacheStorage.open('culina-api-stale-fam');

    let online = true;
    const sw = bootServiceWorker(async (input) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      if (!online) throw new TypeError('Failed to fetch');
      if (url.endsWith('/sw-precache-manifest.json')) {
        return makeBasicResponse(
          JSON.stringify({
            version: 'abc123def456',
            assets: ['/index.html', '/assets/index-AAA.js'],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.endsWith('/index.html')) {
        return makeBasicResponse('<!doctype html><div id="root"></div>', {
          status: 200,
          headers: { 'Content-Type': 'text/html' },
        });
      }
      return makeBasicResponse('console.log("ok");', { status: 200 });
    }, cacheStorage);

    await sw.dispatchLifecycle('install');
    await sw.dispatchLifecycle('activate');

    expect(sw.skipWaiting).toHaveBeenCalledTimes(1);
    expect(sw.claim).toHaveBeenCalledTimes(1);
    expect(await cacheStorage.keys()).toContain('culina-shell-abc123def456');
    expect(await cacheStorage.keys()).not.toContain('culina-shell-old123');
    expect(await cacheStorage.keys()).not.toContain('culina-api-stale-fam');

    // Offline deep-link navigate falls back to precached /index.html.
    online = false;
    const navRequest = new Request('https://culina.local/eat/foods/food-1');
    Object.defineProperty(navRequest, 'mode', { value: 'navigate', configurable: true });
    const navResult = sw.dispatchFetch(navRequest);
    expect(navResult.intercepted).toBe(true);
    const navResponse = await navResult.responsePromise!;
    expect(navResponse.status).toBe(200);
    expect(await navResponse.text()).toContain('<div id="root">');
  });

  it('caches only allowlisted read-only APIs with headerless keys, preserves pagination headers, and never intercepts /api/auth or writes', async () => {
    let online = true;
    const sw = bootServiceWorker(async (input) => {
      if (!online) throw new TypeError('Failed to fetch');
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      if (url.includes('/api/shopping-list')) {
        return makeBasicResponse(JSON.stringify([{ id: 'item-1', title: '番茄' }]), {
          status: 200,
          headers: {
            'Content-Type': 'application/json',
            'X-Total-Count': '25',
            'X-Has-More': 'true',
            'X-Done-Total': '8',
            'X-Done-Has-More': 'false',
            ETag: 'W/"shop-v1"',
          },
        });
      }
      return makeBasicResponse(JSON.stringify({ ok: true }), { status: 200 });
    });

    await sw.dispatchMessage({ type: 'SET_FAMILY_SCOPE', familyId: 'fam-1' });

    // Non-allowlisted routes (/api/auth/*, /api/ai/*) and POST writes are never intercepted.
    expect(sw.dispatchFetch(new Request('https://culina.local/api/auth/me')).intercepted).toBe(false);
    expect(sw.dispatchFetch(new Request('https://culina.local/api/ai/conversations')).intercepted).toBe(false);
    expect(
      sw.dispatchFetch(new Request('https://culina.local/api/shopping-list', { method: 'POST' })).intercepted,
    ).toBe(false);

    // Online GET on allowlisted /api/shopping-list caches response under culina-api-fam-1 without Authorization header.
    const authedReq = new Request('https://culina.local/api/shopping-list?limit=50', {
      headers: { Authorization: 'Bearer super-secret-token' },
    });
    const onlineResult = sw.dispatchFetch(authedReq);
    expect(onlineResult.intercepted).toBe(true);
    await onlineResult.responsePromise!;

    const apiCache = sw.caches.stores.get('culina-api-fam-1');
    expect(apiCache).toBeDefined();
    const storedEntry = apiCache!.entries.get('https://culina.local/api/shopping-list?limit=50');
    expect(storedEntry).toBeDefined();
    expect(storedEntry!.request.headers.get('Authorization')).toBeNull();

    // Offline GET with a rotated token hits the cache and preserves all pagination headers.
    online = false;
    const rotatedReq = new Request('https://culina.local/api/shopping-list?limit=50', {
      headers: { Authorization: 'Bearer rotated-token' },
    });
    const offlineResult = sw.dispatchFetch(rotatedReq);
    const offlineResponse = await offlineResult.responsePromise!;
    expect(offlineResponse.status).toBe(200);
    expect(offlineResponse.headers.get('X-Total-Count')).toBe('25');
    expect(offlineResponse.headers.get('X-Has-More')).toBe('true');
    expect(offlineResponse.headers.get('X-Done-Total')).toBe('8');
    expect(offlineResponse.headers.get('X-Done-Has-More')).toBe('false');
    expect(offlineResponse.headers.get('ETag')).toBe('W/"shop-v1"');
    expect(await offlineResponse.json()).toEqual([{ id: 'item-1', title: '番茄' }]);
  });

  it('recovers family scope across SW idle restart, purges on family switch, CLEAR_API_CACHE, and 401/403 without fallback', async () => {
    const sharedCaches = new MemoryCacheStorage();
    let mode: 'ok' | 'offline' | '401' = 'ok';

    const fetcher = async () => {
      if (mode === 'offline') throw new TypeError('Failed to fetch');
      if (mode === '401') {
        return makeBasicResponse(JSON.stringify({ detail: 'Unauthorized' }), { status: 401 });
      }
      return makeBasicResponse(JSON.stringify([{ id: 'recipe-1' }]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    };

    // First SW instance populates culina-api-fam-a.
    const sw1 = bootServiceWorker(fetcher, sharedCaches);
    await sw1.dispatchMessage({ type: 'SET_FAMILY_SCOPE', familyId: 'fam-a' });
    await sw1.dispatchFetch(new Request('https://culina.local/api/recipes')).responsePromise!;
    expect(await sharedCaches.keys()).toContain('culina-api-fam-a');

    // Simulate SW idle termination & cold restart: new SW instance still serves fam-a offline.
    mode = 'offline';
    const sw2 = bootServiceWorker(fetcher, sharedCaches);
    const offlineAfterRestart = await sw2.dispatchFetch(new Request('https://culina.local/api/recipes')).responsePromise!;
    expect(await offlineAfterRestart.json()).toEqual([{ id: 'recipe-1' }]);

    // Switching family deletes fam-a cache immediately.
    await sw2.dispatchMessage({ type: 'SET_FAMILY_SCOPE', familyId: 'fam-b' });
    expect(await sharedCaches.keys()).not.toContain('culina-api-fam-a');

    // Populate fam-b, then receive 401 -> must return 401 directly and purge culina-api-fam-b.
    mode = 'ok';
    await sw2.dispatchFetch(new Request('https://culina.local/api/food-plan')).responsePromise!;
    expect(await sharedCaches.keys()).toContain('culina-api-fam-b');

    mode = '401';
    const unauthRes = await sw2.dispatchFetch(new Request('https://culina.local/api/food-plan')).responsePromise!;
    expect(unauthRes.status).toBe(401);
    expect(await sharedCaches.keys()).not.toContain('culina-api-fam-b');

    // Subsequent offline request after 401 must NOT serve stale cache.
    mode = 'offline';
    await expect(
      sw2.dispatchFetch(new Request('https://culina.local/api/food-plan')).responsePromise!,
    ).rejects.toThrow();

    // Explicit CLEAR_API_CACHE clears everything cleanly.
    mode = 'ok';
    await sw2.dispatchMessage({ type: 'SET_FAMILY_SCOPE', familyId: 'fam-c' });
    await sw2.dispatchFetch(new Request('https://culina.local/api/inventory/overview')).responsePromise!;
    expect(await sharedCaches.keys()).toContain('culina-api-fam-c');
    await sw2.dispatchMessage({ type: 'CLEAR_API_CACHE' });
    expect(await sharedCaches.keys()).not.toContain('culina-api-fam-c');
  });

  it('prevents an in-flight Family A response from poisoning Family B cache or resurrecting Family A cache after scope switch', async () => {
    let resolveFamilyA: ((res: Response) => void) | undefined;
    const sw = bootServiceWorker(async () => {
      return await new Promise<Response>((resolve) => {
        resolveFamilyA = resolve;
      });
    });

    await sw.dispatchMessage({ type: 'SET_FAMILY_SCOPE', familyId: 'fam-a' });
    const inFlightA = sw.dispatchFetch(new Request('https://culina.local/api/shopping-list')).responsePromise!;

    // Yield so handleAllowlistedApiRequest captures pre-flight scope and enters fetch().
    await Promise.resolve();
    await Promise.resolve();

    // Switch to Family B BEFORE Family A's HTTP response arrives.
    await sw.dispatchMessage({ type: 'SET_FAMILY_SCOPE', familyId: 'fam-b' });

    // Now stale Family A response resolves with 200.
    resolveFamilyA?.(
      makeBasicResponse(JSON.stringify([{ id: 'secret-fam-a-item' }]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
    await inFlightA;

    // Neither culina-api-fam-b nor culina-api-fam-a may contain Family A's stale payload.
    expect(sw.caches.stores.get('culina-api-fam-b')?.entries.size ?? 0).toBe(0);
    expect(await sw.caches.keys()).not.toContain('culina-api-fam-a');
  });

  it('does not purge active family cache when a late pre-refresh 401 arrives after a newer SET_FAMILY_SCOPE epoch', async () => {
    let callIndex = 0;
    let resolveLate401: ((res: Response) => void) | undefined;

    const sw = bootServiceWorker(async () => {
      callIndex += 1;
      if (callIndex === 1) {
        return await new Promise<Response>((resolve) => {
          resolveLate401 = resolve;
        });
      }
      return makeBasicResponse(JSON.stringify([{ id: 'fresh-item' }]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    await sw.dispatchMessage({ type: 'SET_FAMILY_SCOPE', familyId: 'fam-1' });
    const staleReqPromise = sw.dispatchFetch(new Request('https://culina.local/api/shopping-list')).responsePromise!;
    await Promise.resolve();
    await Promise.resolve();

    // Another request refreshes the session and re-syncs scope (bumping scopeEpoch), then caches fresh data.
    await sw.dispatchMessage({ type: 'SET_FAMILY_SCOPE', familyId: 'fam-1' });
    await sw.dispatchFetch(new Request('https://culina.local/api/recipes')).responsePromise!;
    expect(await sw.caches.keys()).toContain('culina-api-fam-1');

    // Now the late pre-refresh 401 completes; because its startEpoch is stale, it must NOT wipe culina-api-fam-1.
    resolveLate401?.(makeBasicResponse(JSON.stringify({ detail: 'Expired token' }), { status: 401 }));
    const staleRes = await staleReqPromise;
    expect(staleRes.status).toBe(401);
    expect(await sw.caches.keys()).toContain('culina-api-fam-1');
  });

  it('serializes cold-restart meta hydration before SET_FAMILY_SCOPE so pre-switch requests cannot poison the new family cache', async () => {
    const sharedCaches = new MemoryCacheStorage();
    const sw1 = bootServiceWorker(
      async () => makeBasicResponse('[]', { status: 200, headers: { 'Content-Type': 'application/json' } }),
      sharedCaches,
    );
    await sw1.dispatchMessage({ type: 'SET_FAMILY_SCOPE', familyId: 'fam-a' });

    // Cold-restarted SW whose first request arrives immediately before SET_FAMILY_SCOPE('fam-b').
    let resolvePreSwitchFetch: ((res: Response) => void) | undefined;
    const sw2 = bootServiceWorker(
      async () =>
        await new Promise<Response>((resolve) => {
          resolvePreSwitchFetch = resolve;
        }),
      sharedCaches,
    );

    const preSwitchReq = sw2.dispatchFetch(new Request('https://culina.local/api/shopping-list')).responsePromise!;
    const switchPromise = sw2.dispatchMessage({ type: 'SET_FAMILY_SCOPE', familyId: 'fam-b' });
    await switchPromise;

    resolvePreSwitchFetch?.(
      makeBasicResponse(JSON.stringify([{ id: 'fam-a-secret' }]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
    await preSwitchReq;

    expect(sharedCaches.stores.get('culina-api-fam-b')?.entries.size ?? 0).toBe(0);
    expect(await sharedCaches.keys()).not.toContain('culina-api-fam-a');
  });
});
