import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  CORE_PUBLIC_SHELL_ASSETS,
  SW_PRECACHE_MANIFEST_FILE,
  SW_VERSION_PLACEHOLDER,
  buildSwPrecacheManifest,
  stampServiceWorkerVersion,
  viteSwPrecacheManifestPlugin,
} from './sw-precache-manifest.mjs';

describe('sw-precache-manifest', () => {
  it('collects entry chunks, static imports, and core boot CSS while excluding lazy workspaces', () => {
    const bundle = {
      'assets/index-AAA.js': {
        type: 'chunk',
        isEntry: true,
        code: 'console.log("entry");',
        imports: ['assets/react-query-vendor-BBB.js'],
        dynamicImports: ['assets/AiWorkspace-ZZZ.js', 'assets/foundation-CCC.css'],
        viteMetadata: { importedCss: ['assets/index-AAA.css'] },
      },
      'assets/react-query-vendor-BBB.js': {
        type: 'chunk',
        isEntry: false,
        code: 'export const q = 1;',
        imports: [],
        dynamicImports: [],
        viteMetadata: { importedCss: [] },
      },
      'assets/AiWorkspace-ZZZ.js': {
        type: 'chunk',
        isEntry: false,
        code: 'export const ai = true;',
        imports: [],
        dynamicImports: [],
        viteMetadata: { importedCss: ['assets/AiWorkspace-ZZZ.css'] },
      },
      'assets/index-AAA.css': {
        type: 'asset',
        source: 'body { color: #2f251e; }',
      },
      'assets/foundation-CCC.css': {
        type: 'asset',
        source: ':root { --bg: #FAF8F5; }',
      },
      'assets/primitives-DDD.css': {
        type: 'asset',
        source: '.ui-button { display: inline-flex; }',
      },
      'assets/route-shell-EEE.css': {
        type: 'asset',
        source: '.app-shell { display: block; }',
      },
      'assets/foundation-STUB.js': {
        type: 'chunk',
        isEntry: false,
        facadeModuleId: '/repo/frontend/src/styles/foundation.css',
        code: '',
        imports: [],
        viteMetadata: { importedCss: ['assets/foundation-CCC.css'] },
      },
      'assets/AiWorkspace-ZZZ.css': {
        type: 'asset',
        source: '.ai-workspace { display: grid; }',
      },
    };

    const manifest = buildSwPrecacheManifest(bundle);
    expect(manifest.version).toMatch(/^[a-f0-9]{12}$/);
    for (const coreAsset of CORE_PUBLIC_SHELL_ASSETS) {
      expect(manifest.assets).toContain(coreAsset);
    }
    expect(manifest.assets).toContain('/assets/index-AAA.js');
    expect(manifest.assets).toContain('/assets/react-query-vendor-BBB.js');
    expect(manifest.assets).toContain('/assets/index-AAA.css');
    expect(manifest.assets).toContain('/assets/foundation-CCC.css');
    expect(manifest.assets).toContain('/assets/primitives-DDD.css');
    expect(manifest.assets).toContain('/assets/route-shell-EEE.css');
    // Pure CSS-facade JS stubs stripped by vite:css-post must never appear in the precache list.
    expect(manifest.assets).not.toContain('/assets/foundation-STUB.js');
    expect(manifest.assets).not.toContain('/assets/AiWorkspace-ZZZ.js');
    expect(manifest.assets).not.toContain('/assets/AiWorkspace-ZZZ.css');

    // Deterministic version changes when asset contents change.
    const same = buildSwPrecacheManifest(bundle);
    expect(same.version).toBe(manifest.version);

    const changed = buildSwPrecacheManifest({
      ...bundle,
      'assets/index-AAA.js': {
        ...bundle['assets/index-AAA.js'],
        code: 'console.log("entry-v2");',
      },
    });
    expect(changed.version).not.toBe(manifest.version);
  });

  it('emits sw-precache-manifest.json in generateBundle and serves dev manifest in configureServer', () => {
    const plugin = viteSwPrecacheManifestPlugin();
    const emitted = [];
    plugin.generateBundle.call(
      { emitFile: (entry) => emitted.push(entry) },
      {},
      {
        'assets/index-111.js': {
          type: 'chunk',
          isEntry: true,
          code: 'export {};',
          imports: [],
          viteMetadata: { importedCss: [] },
        },
      },
    );
    expect(emitted).toHaveLength(1);
    expect(emitted[0].fileName).toBe(SW_PRECACHE_MANIFEST_FILE);
    const parsed = JSON.parse(emitted[0].source);
    expect(parsed.version).toMatch(/^[a-f0-9]{12}$/);
    expect(parsed.assets).toContain('/assets/index-111.js');

    let registeredPath = null;
    let middleware = null;
    plugin.configureServer({
      middlewares: {
        use(routePath, handler) {
          registeredPath = routePath;
          middleware = handler;
        },
      },
    });
    expect(registeredPath).toBe(`/${SW_PRECACHE_MANIFEST_FILE}`);
    const headers = {};
    let body = '';
    const res = {
      statusCode: 0,
      setHeader(name, value) {
        headers[name] = value;
      },
      end(chunk) {
        body = chunk;
      },
    };
    middleware({}, res);
    expect(res.statusCode).toBe(200);
    expect(JSON.parse(body)).toEqual({ version: 'dev', assets: [] });
  });

  it('stamps SW_BUILD_VERSION into dist/sw.js during closeBundle so browser updates trigger across releases', async () => {
    const tempDir = await mkdtemp(path.join(tmpdir(), 'culina-sw-stamp-'));
    try {
      const swFile = path.join(tempDir, 'sw.js');
      await writeFile(swFile, `const SW_BUILD_VERSION = '${SW_VERSION_PLACEHOLDER}';\n`, 'utf8');

      const stamped = await stampServiceWorkerVersion(tempDir, 'deadbeef1234');
      expect(stamped).toBe(true);
      const updated = await readFile(swFile, 'utf8');
      expect(updated).toContain("const SW_BUILD_VERSION = 'deadbeef1234';");
      expect(updated).not.toContain(SW_VERSION_PLACEHOLDER);
    } finally {
      await rm(tempDir, { recursive: true, force: true });
    }
  });
});
