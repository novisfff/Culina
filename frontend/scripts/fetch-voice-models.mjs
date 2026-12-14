#!/usr/bin/env node
import { createHash } from 'node:crypto';
import { mkdir, readFile, stat, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = path.resolve(SCRIPT_DIR, '..');

export const VOICE_MODEL_VERSION = 'v1';
export const DEFAULT_VOICE_MODEL_DIR = path.join(FRONTEND_ROOT, 'public', 'voice-models', VOICE_MODEL_VERSION);

// Default pinyin variants for 「小灶小灶」 matching wenetspeech-3.3M ppinyin tokens.txt.
// Omit inline `#threshold` overrides so runtime `config.keywordsThreshold` (standard vs noisy_kitchen)
// takes effect cleanly inside sherpa-onnx ContextGraph::Build.
export const DEFAULT_KEYWORDS_TXT = [
  'x iǎo z ào x iǎo z ào :1.5 @小灶小灶',
  'x iǎo z ǎo x iǎo z ǎo :1.1 @小灶小灶',
  '',
].join('\n');

export const MODEL_FILE_SPECS = [
  { name: 'sherpa-onnx-kws-vad.js', role: 'wasm_glue' },
  { name: 'sherpa-onnx-kws-vad.wasm', role: 'wasm_binary' },
  { name: 'encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx', role: 'kws_encoder' },
  { name: 'decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx', role: 'kws_decoder' },
  { name: 'joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx', role: 'kws_joiner' },
  { name: 'tokens.txt', role: 'kws_tokens' },
  { name: 'keywords.txt', role: 'kws_keywords' },
  { name: 'silero_vad.onnx', role: 'vad_model' },
];

const SAFE_FILE_NAME_PATTERN = /^[A-Za-z0-9._-]+$/;

export function assertSafeModelFileName(fileName) {
  if (typeof fileName !== 'string' || !SAFE_FILE_NAME_PATTERN.test(fileName) || fileName.includes('..')) {
    throw new Error(`Unsafe voice model file name: ${String(fileName)}`);
  }
}

export function sha256Hex(buffer) {
  return createHash('sha256').update(buffer).digest('hex');
}

export async function buildVoiceModelManifest({
  dir,
  version = VOICE_MODEL_VERSION,
  specs = MODEL_FILE_SPECS,
}) {
  const files = [];
  for (const spec of specs) {
    assertSafeModelFileName(spec.name);
    const fullPath = path.join(dir, spec.name);
    const fileStat = await stat(fullPath);
    if (!fileStat.isFile() || fileStat.size <= 0) {
      throw new Error(`Voice model asset missing or empty: ${fullPath}`);
    }
    const content = await readFile(fullPath);
    files.push({
      name: spec.name,
      role: spec.role,
      path: `/voice-models/${version}/${spec.name}`,
      bytes: content.byteLength,
      sha256: sha256Hex(content),
    });
  }

  return {
    version,
    wakeWord: '小灶小灶',
    generatedAt: new Date().toISOString(),
    files,
  };
}

export async function verifyVoiceModelDirectory({ dir, specs = MODEL_FILE_SPECS }) {
  const manifestPath = path.join(dir, 'manifest.json');
  const manifest = JSON.parse(await readFile(manifestPath, 'utf8'));
  if (!manifest || typeof manifest.version !== 'string' || !Array.isArray(manifest.files)) {
    throw new Error(`Invalid voice model manifest at ${manifestPath}`);
  }
  const mismatches = [];
  const entriesByName = new Map();
  for (const entry of manifest.files) {
    assertSafeModelFileName(entry.name);
    if (entriesByName.has(entry.name)) {
      mismatches.push({ name: entry.name, reason: 'duplicate manifest entry' });
      continue;
    }
    entriesByName.set(entry.name, entry);
  }
  for (const spec of specs) {
    const entry = entriesByName.get(spec.name);
    if (!entry) {
      mismatches.push({ name: spec.name, reason: 'missing from manifest' });
      continue;
    }
    if (entry.role !== spec.role) {
      mismatches.push({ name: spec.name, reason: `role mismatch (${entry.role} !== ${spec.role})` });
    }
  }
  for (const entry of manifest.files) {
    const fullPath = path.join(dir, entry.name);
    let content;
    try {
      content = await readFile(fullPath);
    } catch {
      mismatches.push({ name: entry.name, reason: 'missing' });
      continue;
    }
    if (content.byteLength !== entry.bytes) {
      mismatches.push({ name: entry.name, reason: `size mismatch (${content.byteLength} !== ${entry.bytes})` });
      continue;
    }
    const actualHash = sha256Hex(content);
    if (actualHash !== entry.sha256) {
      mismatches.push({ name: entry.name, reason: `sha256 mismatch (${actualHash} !== ${entry.sha256})` });
    }
  }
  return {
    valid: mismatches.length === 0,
    version: manifest.version,
    fileCount: manifest.files.length,
    mismatches,
  };
}

async function downloadFile(url, destination) {
  const response = await fetch(url);
  if (!response.ok) {
    throw new Error(`Failed to fetch ${url}: HTTP ${response.status}`);
  }
  const bytes = Buffer.from(await response.arrayBuffer());
  await writeFile(destination, bytes);
  return bytes.byteLength;
}

function parseArgs(argv) {
  const options = {
    outDir: DEFAULT_VOICE_MODEL_DIR,
    baseUrl: process.env.VOICE_MODEL_BASE_URL || '',
    manifestOnly: false,
    verifyOnly: false,
    writeDefaultKeywords: false,
  };
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === '--out' && argv[index + 1]) {
      options.outDir = path.resolve(argv[index + 1]);
      index += 1;
    } else if (arg === '--base-url' && argv[index + 1]) {
      options.baseUrl = argv[index + 1];
      index += 1;
    } else if (arg === '--manifest-only') {
      options.manifestOnly = true;
    } else if (arg === '--verify-only') {
      options.verifyOnly = true;
    } else if (arg === '--write-default-keywords') {
      options.writeDefaultKeywords = true;
    }
  }
  return options;
}

async function main() {
  const options = parseArgs(process.argv.slice(2));
  await mkdir(options.outDir, { recursive: true });

  if (options.verifyOnly) {
    const result = await verifyVoiceModelDirectory({ dir: options.outDir });
    if (!result.valid) {
      console.error('[voice-models] Verification failed:', JSON.stringify(result.mismatches, null, 2));
      process.exitCode = 1;
      return;
    }
    console.log(`[voice-models] Verified ${result.fileCount} files (${result.version}) in ${options.outDir}`);
    return;
  }

  const keywordsPath = path.join(options.outDir, 'keywords.txt');
  if (options.writeDefaultKeywords) {
    await writeFile(keywordsPath, DEFAULT_KEYWORDS_TXT, 'utf8');
  } else {
    try {
      await stat(keywordsPath);
    } catch {
      await writeFile(keywordsPath, DEFAULT_KEYWORDS_TXT, 'utf8');
    }
  }

  if (!options.manifestOnly) {
    if (!options.baseUrl) {
      throw new Error(
        'Missing --base-url or VOICE_MODEL_BASE_URL (or pass --manifest-only after building/placing model files).',
      );
    }
    const normalizedBase = options.baseUrl.replace(/\/+$/, '');
    for (const spec of MODEL_FILE_SPECS) {
      if (spec.name === 'keywords.txt' && options.writeDefaultKeywords) {
        continue;
      }
      assertSafeModelFileName(spec.name);
      const url = `${normalizedBase}/${spec.name}`;
      const destination = path.join(options.outDir, spec.name);
      const size = await downloadFile(url, destination);
      console.log(`[voice-models] Downloaded ${spec.name} (${size} bytes)`);
    }
  }

  const manifest = await buildVoiceModelManifest({ dir: options.outDir });
  const manifestPath = path.join(options.outDir, 'manifest.json');
  await writeFile(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`, 'utf8');
  console.log(`[voice-models] Wrote ${manifestPath} (${manifest.files.length} files)`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch((error) => {
    console.error('[voice-models]', error instanceof Error ? error.message : String(error));
    process.exitCode = 1;
  });
}
