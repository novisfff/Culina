import { describe, expect, it, vi } from 'vitest';
import type { VoiceModelLoadProgress, VoiceModelManifest } from '../types';
import { loadVoiceModelAssets, VoiceModelCacheError } from '../voiceModelCache';
import { REQUIRED_MODEL_ROLES } from '../voiceModelManifest';

function makeDeterministicHash(bytes: Uint8Array): Promise<string> {
  // Deterministic 64-char hex digest for fast JSDOM tests.
  let acc = 2166136261;
  for (let index = 0; index < bytes.length; index += 1) {
    acc ^= bytes[index];
    acc = Math.imul(acc, 16777619);
  }
  const hex8 = (acc >>> 0).toString(16).padStart(8, '0');
  return Promise.resolve(hex8.repeat(8));
}

async function buildFixtureAssets(version = 'v1') {
  const payloadByPath = new Map<string, Uint8Array>();
  const files = [];
  for (const role of REQUIRED_MODEL_ROLES) {
    const ext = role === 'wasm_glue' ? 'js' : role === 'wasm_binary' ? 'wasm' : role.includes('tokens') || role.includes('keywords') ? 'txt' : 'onnx';
    const name = `${role}.${ext}`;
    const path = `/voice-models/${version}/${name}`;
    const bytes = new TextEncoder().encode(`payload-${version}-${role}`);
    payloadByPath.set(path, bytes);
    files.push({
      name,
      role,
      path,
      bytes: bytes.byteLength,
      sha256: await makeDeterministicHash(bytes),
    });
  }
  const manifest: VoiceModelManifest = {
    version,
    wakeWord: '小灶小灶',
    files,
  };
  return { manifest, payloadByPath };
}

function createMockCacheStorage(initialCaches: Record<string, Map<string, Response>> = {}) {
  const store = new Map<string, Map<string, Response>>(
    Object.entries(initialCaches),
  );
  const deletedKeys: string[] = [];

  const cacheStorage = {
    open: vi.fn(async (name: string) => {
      if (!store.has(name)) {
        store.set(name, new Map());
      }
      const entries = store.get(name)!;
      return {
        match: vi.fn(async (request: RequestInfo | URL) => {
          const key = typeof request === 'string' ? request : String(request);
          const found = entries.get(key);
          return found ? found.clone() : undefined;
        }),
        put: vi.fn(async (request: RequestInfo | URL, response: Response) => {
          const key = typeof request === 'string' ? request : String(request);
          entries.set(key, response.clone());
        }),
        delete: vi.fn(async (request: RequestInfo | URL) => {
          const key = typeof request === 'string' ? request : String(request);
          return entries.delete(key);
        }),
      } as unknown as Cache;
    }),
    keys: vi.fn(async () => Array.from(store.keys())),
    delete: vi.fn(async (name: string) => {
      deletedKeys.push(name);
      return store.delete(name);
    }),
  } as unknown as CacheStorage;

  return { cacheStorage, store, deletedKeys };
}

describe('voiceModelCache', () => {
  it('downloads, verifies SHA-256, populates CacheStorage, cleans stale voice caches, and serves subsequent calls from cache', async () => {
    const { manifest, payloadByPath } = await buildFixtureAssets('v1');
    const { cacheStorage, deletedKeys } = createMockCacheStorage({
      'culina-voice-models-v0': new Map(),
      'culina-shell-abc123': new Map(),
    });

    const fetchImpl = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : String(input);
      if (url.endsWith('/manifest.json')) {
        return new Response(JSON.stringify(manifest), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      const bytes = payloadByPath.get(url);
      if (!bytes) {
        return new Response('Not found', { status: 404 });
      }
      return new Response(bytes.slice().buffer, { status: 200 });
    });

    const progressEvents: VoiceModelLoadProgress[] = [];
    const first = await loadVoiceModelAssets({
      fetchImpl: fetchImpl as unknown as typeof fetch,
      cacheStorage,
      digestSha256: makeDeterministicHash,
      onProgress: (event) => progressEvents.push(event),
    });

    expect(first.manifest.version).toBe('v1');
    expect(first.glueUrl).toBe('/voice-models/v1/wasm_glue.js');
    expect(Object.keys(first.filesByRole)).toHaveLength(REQUIRED_MODEL_ROLES.length);
    expect(progressEvents[progressEvents.length - 1]?.percent).toBe(100);
    expect(progressEvents[progressEvents.length - 1]?.fromCache).toBe(false);
    // Deletes obsolete voice model cache, preserves unrelated shell cache.
    expect(deletedKeys).toEqual(['culina-voice-models-v0']);

    // Second call should fetch only manifest.json and satisfy all model assets from CacheStorage.
    fetchImpl.mockClear();
    const cachedProgress: VoiceModelLoadProgress[] = [];
    const second = await loadVoiceModelAssets({
      fetchImpl: fetchImpl as unknown as typeof fetch,
      cacheStorage,
      digestSha256: makeDeterministicHash,
      onProgress: (event) => cachedProgress.push(event),
    });

    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(fetchImpl).toHaveBeenCalledWith('/voice-models/v1/manifest.json', expect.any(Object));
    expect(second.filesByRole.vad_model.byteLength).toBe(payloadByPath.get('/voice-models/v1/vad_model.onnx')?.byteLength);
    expect(cachedProgress[cachedProgress.length - 1]?.fromCache).toBe(true);
  });

  it('maps manifest 404 and HTML SPA fallback to models_not_installed', async () => {
    const fetch404 = vi.fn(async () => new Response('missing', { status: 404 }));
    await expect(
      loadVoiceModelAssets({
        fetchImpl: fetch404 as unknown as typeof fetch,
        cacheStorage: null,
        digestSha256: makeDeterministicHash,
      }),
    ).rejects.toMatchObject({
      name: 'VoiceModelCacheError',
      code: 'models_not_installed',
    });

    const fetchHtml = vi.fn(async () => new Response('<!doctype html><html></html>', {
      status: 200,
      headers: { 'Content-Type': 'text/html; charset=utf-8' },
    }));
    await expect(
      loadVoiceModelAssets({
        fetchImpl: fetchHtml as unknown as typeof fetch,
        cacheStorage: null,
        digestSha256: makeDeterministicHash,
      }),
    ).rejects.toMatchObject({
      name: 'VoiceModelCacheError',
      code: 'models_not_installed',
    });
  });

  it('rejects tampered model downloads without polluting CacheStorage', async () => {
    const { manifest, payloadByPath } = await buildFixtureAssets('v1');
    const { cacheStorage, store } = createMockCacheStorage();

    const fetchTampered = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : String(input);
      if (url.endsWith('/manifest.json')) {
        return new Response(JSON.stringify(manifest), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.endsWith('vad_model.onnx')) {
        const expected = payloadByPath.get(url)!;
        const tampered = new Uint8Array(expected.byteLength);
        tampered.fill(0xff);
        return new Response(tampered.buffer, { status: 200 });
      }
      const bytes = payloadByPath.get(url)!;
      return new Response(bytes.slice().buffer, { status: 200 });
    });

    let caught: unknown = null;
    try {
      await loadVoiceModelAssets({
        fetchImpl: fetchTampered as unknown as typeof fetch,
        cacheStorage,
        digestSha256: makeDeterministicHash,
      });
    } catch (error) {
      caught = error;
    }

    expect(caught).toBeInstanceOf(VoiceModelCacheError);
    expect((caught as VoiceModelCacheError).code).toBe('model_integrity_failed');
    expect(store.get('culina-voice-models-v1')?.has('/voice-models/v1/vad_model.onnx')).toBeFalsy();
  });

  it('rejects unsafe paths in manifest', async () => {
    const { manifest } = await buildFixtureAssets('v1');
    manifest.files[0] = {
      ...manifest.files[0]!,
      path: 'https://evil.example/wasm_glue.js',
    };

    const fetchEvil = vi.fn(async () => new Response(JSON.stringify(manifest), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }));

    await expect(
      loadVoiceModelAssets({
        fetchImpl: fetchEvil as unknown as typeof fetch,
        cacheStorage: null,
        digestSha256: makeDeterministicHash,
      }),
    ).rejects.toMatchObject({
      code: 'model_integrity_failed',
    });
  });

  it('cancels stream reader and normalizes mid-stream read errors to model_download_failed', async () => {
    const { manifest } = await buildFixtureAssets('v1');
    const cancelSpy = vi.fn(async () => undefined);
    const releaseLockSpy = vi.fn();

    const fetchBrokenStream = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : String(input);
      if (url.endsWith('/manifest.json')) {
        return new Response(JSON.stringify(manifest), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return {
        ok: true,
        status: 200,
        headers: new Headers(),
        body: {
          getReader: () => ({
            read: vi.fn(async () => {
              throw new TypeError('network connection lost');
            }),
            cancel: cancelSpy,
            releaseLock: releaseLockSpy,
          }),
        },
      } as unknown as Response;
    });

    await expect(
      loadVoiceModelAssets({
        fetchImpl: fetchBrokenStream as unknown as typeof fetch,
        cacheStorage: null,
        digestSha256: makeDeterministicHash,
      }),
    ).rejects.toMatchObject({
      name: 'VoiceModelCacheError',
      code: 'model_download_failed',
    });

    expect(cancelSpy).toHaveBeenCalledTimes(1);
    expect(releaseLockSpy).toHaveBeenCalledTimes(1);
  });
});
