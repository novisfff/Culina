import type {
  CookingVoiceErrorCode,
  VoiceModelAssets,
  VoiceModelFileRole,
  VoiceModelLoadProgress,
  VoiceModelManifest,
  VoiceModelManifestFile,
} from './types';
import {
  VOICE_MODEL_CACHE_PREFIX,
  VOICE_MODEL_MANIFEST_URL,
  validateVoiceModelManifest,
} from './voiceModelManifest';

export class VoiceModelCacheError extends Error {
  readonly code: CookingVoiceErrorCode;

  constructor(code: CookingVoiceErrorCode, message: string) {
    super(message);
    this.name = 'VoiceModelCacheError';
    this.code = code;
  }
}

export type LoadVoiceModelAssetsOptions = {
  manifestUrl?: string;
  onProgress?: (progress: VoiceModelLoadProgress) => void;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
  cacheStorage?: CacheStorage | null;
  digestSha256?: (bytes: Uint8Array) => Promise<string>;
};

function isAbortError(reason: unknown): boolean {
  return (
    (reason instanceof DOMException && reason.name === 'AbortError')
    || (reason instanceof Error && reason.name === 'AbortError')
  );
}

function throwIfAborted(signal?: AbortSignal): void {
  if (signal?.aborted) {
    throw new VoiceModelCacheError('aborted', '已取消加载语音模型');
  }
}

async function defaultDigestSha256(bytes: Uint8Array): Promise<string> {
  if (typeof crypto === 'undefined' || !crypto.subtle) {
    throw new VoiceModelCacheError(
      'model_integrity_failed',
      '当前浏览器上下文不支持模型完整性校验（请通过 HTTPS 访问）',
    );
  }
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  const digest = await crypto.subtle.digest('SHA-256', copy.buffer);
  const view = new Uint8Array(digest);
  let hex = '';
  for (let index = 0; index < view.length; index += 1) {
    hex += view[index].toString(16).padStart(2, '0');
  }
  return hex;
}

function resolveCacheStorage(override?: CacheStorage | null): CacheStorage | null {
  if (override !== undefined) return override;
  if (typeof caches === 'undefined') return null;
  return caches;
}

async function openModelCache(cacheStorage: CacheStorage | null, version: string): Promise<Cache | null> {
  if (!cacheStorage) return null;
  try {
    return await cacheStorage.open(`${VOICE_MODEL_CACHE_PREFIX}${version}`);
  } catch {
    return null;
  }
}

export async function cleanupObsoleteVoiceModelCaches(
  activeVersion: string,
  cacheStorageOverride?: CacheStorage | null,
): Promise<void> {
  const storage = resolveCacheStorage(cacheStorageOverride);
  if (!storage) return;
  const activeKey = `${VOICE_MODEL_CACHE_PREFIX}${activeVersion}`;
  try {
    const keys = await storage.keys();
    await Promise.all(
      keys
        .filter((key) => key.startsWith(VOICE_MODEL_CACHE_PREFIX) && key !== activeKey)
        .map((key) => storage.delete(key)),
    );
  } catch {
    // Best-effort cleanup; never block model loading.
  }
}

async function fetchManifest(
  manifestUrl: string,
  fetchImpl: typeof fetch,
  signal?: AbortSignal,
): Promise<VoiceModelManifest> {
  throwIfAborted(signal);
  let response: Response;
  try {
    response = await fetchImpl(manifestUrl, { cache: 'no-cache', signal });
  } catch (reason) {
    if (isAbortError(reason) || signal?.aborted) {
      throw new VoiceModelCacheError('aborted', '已取消加载语音模型');
    }
    throw new VoiceModelCacheError('model_download_failed', '无法连接服务器获取语音模型清单，请检查网络后重试');
  }

  if (response.status === 404) {
    throw new VoiceModelCacheError(
      'models_not_installed',
      '当前环境未安装离线唤醒模型，可继续点击麦克风按钮手动语音提问',
    );
  }
  if (!response.ok) {
    throw new VoiceModelCacheError(
      'model_download_failed',
      `获取语音模型清单失败（HTTP ${response.status}）`,
    );
  }

  const contentType = response.headers?.get?.('content-type') ?? '';
  if (contentType.toLowerCase().includes('text/html')) {
    throw new VoiceModelCacheError(
      'models_not_installed',
      '当前环境未安装离线唤醒模型，可继续点击麦克风按钮手动语音提问',
    );
  }

  let parsed: unknown;
  try {
    parsed = await response.json();
  } catch (reason) {
    if (isAbortError(reason) || signal?.aborted) {
      throw new VoiceModelCacheError('aborted', '已取消加载语音模型');
    }
    throw new VoiceModelCacheError(
      'models_not_installed',
      '当前环境未安装有效的离线唤醒模型清单',
    );
  }

  try {
    return validateVoiceModelManifest(parsed);
  } catch (reason) {
    throw new VoiceModelCacheError(
      'model_integrity_failed',
      reason instanceof Error ? reason.message : '语音模型清单校验失败',
    );
  }
}

async function readResponseBytesWithProgress(
  response: Response,
  fileName: string,
  expectedBytes: number,
  onChunk: (deltaBytes: number) => void,
  signal?: AbortSignal,
): Promise<Uint8Array> {
  if (!response.body || typeof response.body.getReader !== 'function') {
    try {
      const buffer = await response.arrayBuffer();
      throwIfAborted(signal);
      const bytes = new Uint8Array(buffer);
      onChunk(bytes.byteLength);
      return bytes;
    } catch (reason) {
      if (reason instanceof VoiceModelCacheError) throw reason;
      if (isAbortError(reason) || signal?.aborted) {
        throw new VoiceModelCacheError('aborted', '已取消加载语音模型');
      }
      throw new VoiceModelCacheError('model_download_failed', `读取语音模型失败：${fileName}`);
    }
  }

  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  let completed = false;

  try {
    while (true) {
      throwIfAborted(signal);
      const { done, value } = await reader.read();
      if (done) {
        completed = true;
        break;
      }
      if (value && value.byteLength > 0) {
        chunks.push(value);
        total += value.byteLength;
        onChunk(value.byteLength);
        // Guard against runaway oversized responses exceeding declared manifest size.
        if (total > expectedBytes * 2 + 1024 * 1024) {
          throw new VoiceModelCacheError('model_integrity_failed', '下载的模型文件大小异常');
        }
      }
    }
  } catch (reason) {
    if (reason instanceof VoiceModelCacheError) throw reason;
    if (isAbortError(reason) || signal?.aborted) {
      throw new VoiceModelCacheError('aborted', '已取消加载语音模型');
    }
    throw new VoiceModelCacheError('model_download_failed', `下载语音模型中断：${fileName}`);
  } finally {
    if (!completed) {
      try {
        await reader.cancel();
      } catch {
        // Ignore stream cancellation errors.
      }
    }
    try {
      reader.releaseLock();
    } catch {
      // Ignore release errors when stream is already closed.
    }
  }

  const merged = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return merged;
}

async function verifyBytes(
  file: VoiceModelManifestFile,
  bytes: Uint8Array,
  digestSha256: (bytes: Uint8Array) => Promise<string>,
): Promise<boolean> {
  if (bytes.byteLength !== file.bytes) {
    return false;
  }
  const actualHash = (await digestSha256(bytes)).toLowerCase();
  return actualHash === file.sha256.toLowerCase();
}

function contentTypeForModelFile(name: string): string {
  if (name.endsWith('.wasm')) return 'application/wasm';
  if (name.endsWith('.js')) return 'application/javascript; charset=utf-8';
  if (name.endsWith('.txt')) return 'text/plain; charset=utf-8';
  return 'application/octet-stream';
}

export async function loadVoiceModelAssets(
  options: LoadVoiceModelAssetsOptions = {},
): Promise<VoiceModelAssets> {
  const fetchImpl = options.fetchImpl ?? fetch;
  const manifestUrl = options.manifestUrl ?? VOICE_MODEL_MANIFEST_URL;
  const digestSha256 = options.digestSha256 ?? defaultDigestSha256;
  const cacheStorage = resolveCacheStorage(options.cacheStorage);

  const manifest = await fetchManifest(manifestUrl, fetchImpl, options.signal);
  const totalBytes = manifest.files.reduce((sum, file) => sum + file.bytes, 0);
  const cache = await openModelCache(cacheStorage, manifest.version);

  let loadedBytes = 0;
  let allFromCache = true;
  const emitProgress = (currentFile?: string) => {
    const clampedLoaded = Math.min(loadedBytes, totalBytes);
    const percent = totalBytes > 0 ? Math.min(100, Math.round((clampedLoaded / totalBytes) * 100)) : 100;
    options.onProgress?.({
      loadedBytes: clampedLoaded,
      totalBytes,
      percent,
      currentFile,
      fromCache: allFromCache,
    });
  };

  emitProgress();

  const filesByRole = {} as Record<VoiceModelFileRole, Uint8Array>;
  let glueUrl = '';

  for (const file of manifest.files) {
    throwIfAborted(options.signal);
    if (file.role === 'wasm_glue') {
      glueUrl = file.path;
    }

    let resolvedBytes: Uint8Array | null = null;
    if (cache) {
      try {
        const cached = await cache.match(file.path);
        if (cached) {
          const cachedBytes = new Uint8Array(await cached.arrayBuffer());
          if (await verifyBytes(file, cachedBytes, digestSha256)) {
            resolvedBytes = cachedBytes;
            loadedBytes += file.bytes;
            emitProgress(file.name);
          } else {
            await cache.delete(file.path);
          }
        }
      } catch {
        // Ignore broken cache entries and fall through to network fetch.
      }
    }

    if (!resolvedBytes) {
      allFromCache = false;
      const baseLoaded = loadedBytes;
      let fileLoaded = 0;

      let response: Response;
      try {
        response = await fetchImpl(file.path, { signal: options.signal });
      } catch (reason) {
        if (isAbortError(reason) || options.signal?.aborted) {
          throw new VoiceModelCacheError('aborted', '已取消加载语音模型');
        }
        throw new VoiceModelCacheError('model_download_failed', `下载语音模型失败：${file.name}`);
      }

      if (response.status === 404) {
        throw new VoiceModelCacheError(
          'models_not_installed',
          `离线唤醒模型缺少文件：${file.name}`,
        );
      }
      if (!response.ok) {
        throw new VoiceModelCacheError(
          'model_download_failed',
          `下载语音模型失败：${file.name}（HTTP ${response.status}）`,
        );
      }

      const downloaded = await readResponseBytesWithProgress(
        response,
        file.name,
        file.bytes,
        (delta) => {
          fileLoaded += delta;
          loadedBytes = baseLoaded + Math.min(fileLoaded, file.bytes);
          emitProgress(file.name);
        },
        options.signal,
      );

      throwIfAborted(options.signal);

      if (!(await verifyBytes(file, downloaded, digestSha256))) {
        throw new VoiceModelCacheError(
          'model_integrity_failed',
          `语音模型完整性校验失败：${file.name}`,
        );
      }

      loadedBytes = baseLoaded + file.bytes;
      emitProgress(file.name);
      resolvedBytes = downloaded;

      if (cache) {
        try {
          const copyForCache = new Uint8Array(downloaded.byteLength);
          copyForCache.set(downloaded);
          await cache.put(
            file.path,
            new Response(copyForCache.buffer, {
              headers: {
                'Content-Type': contentTypeForModelFile(file.name),
                'X-Culina-Voice-Sha256': file.sha256,
              },
            }),
          );
        } catch {
          // QuotaExceeded / private mode should still allow in-memory execution.
        }
      }
    }

    filesByRole[file.role] = resolvedBytes;
  }

  await cleanupObsoleteVoiceModelCaches(manifest.version, cacheStorage);
  emitProgress();

  return {
    manifest,
    glueUrl,
    filesByRole,
  };
}
