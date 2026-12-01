// @vitest-environment node
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

describe('App workspace scroll reset', () => {
  it('resets the persistent app content scroller when navigation changes', () => {
    const source = readFileSync(resolve(__dirname, 'useAppNavigationEffects.ts'), 'utf8');

    expect(source).toContain("document.querySelector<HTMLElement>('.app-content')");
    expect(source).toContain("?.scrollTo({ top: 0, left: 0, behavior: 'auto' })");
  });

  it('keeps all React hooks in App above its conditional auth/boot early returns', () => {
    const appSource = readFileSync(resolve(__dirname, '../App.tsx'), 'utf8');
    const firstEarlyReturnIndex = appSource.indexOf('if (authInitializing)');
    expect(firstEarlyReturnIndex).toBeGreaterThan(0);

    const afterEarlyReturn = appSource.slice(firstEarlyReturnIndex);
    const hooksAfterReturn = afterEarlyReturn.match(/\buse[A-Z]\w*\s*\(/g) ?? [];
    expect(hooksAfterReturn).toEqual([]);
  });
});
