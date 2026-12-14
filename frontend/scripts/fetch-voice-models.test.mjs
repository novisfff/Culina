import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import {
  assertSafeModelFileName,
  buildVoiceModelManifest,
  DEFAULT_KEYWORDS_TXT,
  MODEL_FILE_SPECS,
  verifyVoiceModelDirectory,
} from './fetch-voice-models.mjs';

const tempDirs = [];

afterEach(async () => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop();
    if (dir) {
      await rm(dir, { recursive: true, force: true });
    }
  }
});

describe('fetch-voice-models manifest and verification', () => {
  it('builds a SHA-256 manifest and passes directory verification', async () => {
    const dir = await mkdtemp(path.join(os.tmpdir(), 'culina-voice-models-'));
    tempDirs.push(dir);

    for (const spec of MODEL_FILE_SPECS) {
      const content = spec.name === 'keywords.txt'
        ? DEFAULT_KEYWORDS_TXT
        : `synthetic-content-for-${spec.name}`;
      await writeFile(path.join(dir, spec.name), content, 'utf8');
    }

    const manifest = await buildVoiceModelManifest({ dir });
    expect(manifest.version).toBe('v1');
    expect(manifest.wakeWord).toBe('小灶小灶');
    expect(manifest.files).toHaveLength(MODEL_FILE_SPECS.length);
    for (const entry of manifest.files) {
      expect(entry.path).toBe(`/voice-models/v1/${entry.name}`);
      expect(entry.bytes).toBeGreaterThan(0);
      expect(entry.sha256).toMatch(/^[a-f0-9]{64}$/);
    }

    await writeFile(path.join(dir, 'manifest.json'), JSON.stringify(manifest, null, 2), 'utf8');
    const verified = await verifyVoiceModelDirectory({ dir });
    expect(verified).toEqual({
      valid: true,
      version: 'v1',
      fileCount: MODEL_FILE_SPECS.length,
      mismatches: [],
    });

    // Tamper with one file and verify mismatch is caught.
    await writeFile(path.join(dir, 'silero_vad.onnx'), 'tampered-bytes', 'utf8');
    const tampered = await verifyVoiceModelDirectory({ dir });
    expect(tampered.valid).toBe(false);
    expect(tampered.mismatches).toHaveLength(1);
    expect(tampered.mismatches[0]?.name).toBe('silero_vad.onnx');

    // Empty manifest files list must fail required-asset completeness check.
    await writeFile(path.join(dir, 'manifest.json'), JSON.stringify({ version: 'v1', files: [] }), 'utf8');
    const emptyManifest = await verifyVoiceModelDirectory({ dir });
    expect(emptyManifest.valid).toBe(false);
    expect(emptyManifest.mismatches).toHaveLength(MODEL_FILE_SPECS.length);
  });

  it('rejects unsafe path traversal filenames and keeps DEFAULT_KEYWORDS_TXT free of inline threshold overrides', () => {
    expect(() => assertSafeModelFileName('../secret.txt')).toThrow(/Unsafe voice model file name/);
    expect(() => assertSafeModelFileName('dir/model.onnx')).toThrow(/Unsafe voice model file name/);
    expect(() => assertSafeModelFileName('')).toThrow(/Unsafe voice model file name/);
    expect(DEFAULT_KEYWORDS_TXT).toContain('@小灶小灶');
    expect(DEFAULT_KEYWORDS_TXT).not.toMatch(/#\d/);
  });
});
