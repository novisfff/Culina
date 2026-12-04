import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  clearServiceWorkerApiCaches,
  initServiceWorkerBridge,
  resetServiceWorkerBridgeForTests,
  syncServiceWorkerFamilyScope,
} from './serviceWorkerBridge';

describe('serviceWorkerBridge', () => {
  const originalCachesDescriptor = Object.getOwnPropertyDescriptor(globalThis, 'caches');
  const originalSwDescriptor = Object.getOwnPropertyDescriptor(navigator, 'serviceWorker');

  beforeEach(() => {
    resetServiceWorkerBridgeForTests();
  });

  afterEach(() => {
    resetServiceWorkerBridgeForTests();
    if (originalCachesDescriptor) {
      Object.defineProperty(globalThis, 'caches', originalCachesDescriptor);
    } else {
      delete (globalThis as Record<string, unknown>).caches;
    }
    if (originalSwDescriptor) {
      Object.defineProperty(navigator, 'serviceWorker', originalSwDescriptor);
    } else {
      delete (navigator as unknown as Record<string, unknown>).serviceWorker;
    }
    vi.restoreAllMocks();
  });

  it('posts SET_FAMILY_SCOPE and CLEAR_API_CACHE to SW AND purges window.caches directly', async () => {
    const postMessage = vi.fn();
    const listeners = new Map<string, Array<() => void>>();
    const mockSwContainer = {
      controller: { postMessage },
      addEventListener: vi.fn((event: string, fn: () => void) => {
        const list = listeners.get(event) ?? [];
        list.push(fn);
        listeners.set(event, list);
      }),
      removeEventListener: vi.fn(),
    };
    Object.defineProperty(navigator, 'serviceWorker', {
      configurable: true,
      value: mockSwContainer,
    });

    const cacheKeys = new Set(['culina-shell-v1', 'culina-api-fam-1', 'culina-api-fam-2']);
    const metaDelete = vi.fn(async () => true);
    const mockCaches = {
      keys: vi.fn(async () => Array.from(cacheKeys)),
      delete: vi.fn(async (key: string) => cacheKeys.delete(key)),
      open: vi.fn(async () => ({ delete: metaDelete })),
    };
    Object.defineProperty(globalThis, 'caches', {
      configurable: true,
      value: mockCaches,
    });

    initServiceWorkerBridge();

    // Syncing to fam-2 notifies SW and deletes culina-api-fam-1 directly while keeping shell & fam-2.
    await syncServiceWorkerFamilyScope('fam-2');
    expect(postMessage).toHaveBeenCalledWith({ type: 'SET_FAMILY_SCOPE', familyId: 'fam-2' });
    expect(cacheKeys.has('culina-api-fam-1')).toBe(false);
    expect(cacheKeys.has('culina-api-fam-2')).toBe(true);
    expect(cacheKeys.has('culina-shell-v1')).toBe(true);

    // Controller change re-syncs current familyId to the newly active SW.
    postMessage.mockClear();
    for (const handler of listeners.get('controllerchange') ?? []) {
      handler();
    }
    expect(postMessage).toHaveBeenCalledWith({ type: 'SET_FAMILY_SCOPE', familyId: 'fam-2' });

    // Clearing API caches deletes all culina-api-* and family-scope meta while preserving culina-shell-*.
    postMessage.mockClear();
    await clearServiceWorkerApiCaches();
    expect(postMessage).toHaveBeenCalledWith({ type: 'CLEAR_API_CACHE' });
    expect(metaDelete).toHaveBeenCalledWith('/__culina_sw_family_scope__');
    expect(cacheKeys.has('culina-api-fam-2')).toBe(false);
    expect(cacheKeys.has('culina-shell-v1')).toBe(true);
  });

  it('degrades cleanly without throwing when window.caches throws SecurityError', async () => {
    Object.defineProperty(globalThis, 'caches', {
      configurable: true,
      get() {
        throw new DOMException('Blocked', 'SecurityError');
      },
    });
    await expect(syncServiceWorkerFamilyScope('fam-1')).resolves.toBeUndefined();
    await expect(clearServiceWorkerApiCaches()).resolves.toBeUndefined();
  });
});
