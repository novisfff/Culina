import { createHash } from 'node:crypto';

export const SW_PRECACHE_MANIFEST_FILE = 'sw-precache-manifest.json';

export const CORE_PUBLIC_SHELL_ASSETS = [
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
];

const CORE_BOOT_STYLE_PATTERN = /(^|\/)(foundation|primitives|route-shell)(-[^/]+)?\.css$/i;

function compareText(left, right) {
  return left < right ? -1 : left > right ? 1 : 0;
}

function toPublicPath(fileName) {
  const normalized = String(fileName || '').replace(/^\/+/, '');
  return normalized ? `/${normalized}` : '/';
}

function sourceToBuffer(value) {
  if (Buffer.isBuffer(value)) return value;
  if (value instanceof Uint8Array) return Buffer.from(value);
  return Buffer.from(String(value ?? ''), 'utf8');
}

/**
 * Builds a deterministic, compact Service Worker precache manifest containing only
 * the core application shell (index HTML, entry JS/CSS, static entry imports, boot
 * shell stylesheets, icons, and webmanifest). Lazy domain workspaces and private data
 * are never included.
 */
export function buildSwPrecacheManifest(bundle = {}) {
  const chunksByFile = new Map();
  const assetsByFile = new Map();

  for (const [fileName, output] of Object.entries(bundle)) {
    if (!output || typeof output !== 'object') continue;
    if (output.type === 'chunk') {
      chunksByFile.set(fileName, output);
    } else if (output.type === 'asset') {
      assetsByFile.set(fileName, output);
    }
  }

  const selectedFiles = new Set();
  const visitedChunks = new Set();

  function visitStaticChunk(fileName) {
    if (visitedChunks.has(fileName)) return;
    visitedChunks.add(fileName);
    const chunk = chunksByFile.get(fileName);
    if (!chunk) return;
    selectedFiles.add(fileName);
    for (const cssFile of chunk.viteMetadata?.importedCss ?? []) {
      selectedFiles.add(cssFile);
    }
    for (const imported of chunk.imports ?? []) {
      visitStaticChunk(imported);
    }
  }

  for (const [fileName, chunk] of chunksByFile.entries()) {
    if (chunk.isEntry) {
      visitStaticChunk(fileName);
    }
  }

  // Include core boot CSS files dynamically imported by main.tsx so the offline shell renders styled.
  for (const [fileName] of assetsByFile.entries()) {
    if (CORE_BOOT_STYLE_PATTERN.test(fileName)) {
      selectedFiles.add(fileName);
    }
  }
  for (const [fileName, chunk] of chunksByFile.entries()) {
    const facade = String(chunk.facadeModuleId ?? '');
    if (CORE_BOOT_STYLE_PATTERN.test(facade) || CORE_BOOT_STYLE_PATTERN.test(fileName)) {
      visitStaticChunk(fileName);
    }
  }

  const assetPaths = [
    ...new Set([
      ...CORE_PUBLIC_SHELL_ASSETS,
      ...Array.from(selectedFiles).map(toPublicPath),
    ]),
  ].sort(compareText);

  const hash = createHash('sha256');
  for (const assetPath of assetPaths) {
    hash.update(assetPath);
    hash.update('\0');
    const bundleKey = assetPath.replace(/^\/+/, '');
    const chunk = chunksByFile.get(bundleKey);
    const asset = assetsByFile.get(bundleKey);
    if (chunk && typeof chunk.code === 'string') {
      hash.update(sourceToBuffer(chunk.code));
    } else if (asset && asset.source !== undefined) {
      hash.update(sourceToBuffer(asset.source));
    }
    hash.update('\n');
  }

  return {
    version: hash.digest('hex').slice(0, 12),
    assets: assetPaths,
  };
}

export function viteSwPrecacheManifestPlugin() {
  return {
    name: 'culina-sw-precache-manifest',
    configureServer(server) {
      server.middlewares.use(`/${SW_PRECACHE_MANIFEST_FILE}`, (_req, res) => {
        res.statusCode = 200;
        res.setHeader('Content-Type', 'application/json; charset=utf-8');
        res.setHeader('Cache-Control', 'no-cache, no-store, must-revalidate');
        res.end(JSON.stringify({ version: 'dev', assets: [] }));
      });
    },
    generateBundle(_outputOptions, bundle) {
      const manifest = buildSwPrecacheManifest(bundle);
      this.emitFile({
        type: 'asset',
        fileName: SW_PRECACHE_MANIFEST_FILE,
        source: `${JSON.stringify(manifest, null, 2)}\n`,
      });
    },
  };
}
