import { configDefaults, defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import bundleEntrypoints from './scripts/bundle-entrypoints.json';

// The manifest builders are Node ESM scripts so they can be tested independently of Vite.
import { viteFrontendHealthManifestPlugin } from './scripts/bundle-manifest.mjs';
import { viteSwPrecacheManifestPlugin } from './scripts/sw-precache-manifest.mjs';

export default defineConfig({
  plugins: [
    react(),
    viteFrontendHealthManifestPlugin({ entryConfig: bundleEntrypoints }),
    viteSwPrecacheManifestPlugin(),
  ],
  build: {
    manifest: true,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('/node_modules/@tanstack/react-query/') || id.includes('/node_modules/@tanstack/query-core/')) {
            return 'react-query-vendor';
          }
          return undefined;
        },
      },
    },
  },
  server: {
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8010',
        changeOrigin: true,
        ws: true,
        timeout: 0,
        proxyTimeout: 0,
      },
    },
  },
  test: {
    environment: 'jsdom',
    environmentMatchGlobs: [['scripts/**', 'node']],
    setupFiles: ['./src/test/setup.ts'],
    exclude: [...configDefaults.exclude, 'e2e/**'],
    // Several workspace tests exercise real async rendering paths. Run files
    // serially so their behavioral timeouts are not starved by unrelated JSDOM work.
    fileParallelism: false,
    coverage: {
      provider: 'v8',
      reporter: ['text-summary', 'json', 'json-summary'],
      reportsDirectory: './coverage',
      include: ['src/**/*.{ts,tsx}'],
      exclude: ['src/**/*.test.{ts,tsx}', 'src/test/**', 'src/vite-env.d.ts'],
    },
  },
});
