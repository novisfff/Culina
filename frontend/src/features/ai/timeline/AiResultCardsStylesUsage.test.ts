// @vitest-environment node
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

describe('AI result card styles', () => {
  const styles = readFileSync(resolve(__dirname, '../../../styles/09-ai-workspace.css'), 'utf8');

  it('renders entity navigation as an inline text action instead of a native button', () => {
    expect(styles).toMatch(/\.ai-entity-open-button\s*\{[\s\S]*?width:\s*fit-content;[\s\S]*?padding:\s*0;[\s\S]*?border:\s*0;[\s\S]*?background:\s*transparent;/);
    expect(styles).toMatch(/\.ai-operation-result-item-copy p\s*\{[\s\S]*?margin:\s*0;/);
  });

  it('keeps result card lists cleanly inset without negative margin-inline border collisions', () => {
    expect(styles).not.toMatch(/\.ai-query-(?:recommendation|inventory)-list\s*\{[^}]*margin-inline:\s*calc\(/);
    expect(styles).toMatch(/\.ai-operation-result-card \.ai-query-recommendation-list\s*\{[^}]*margin-inline:\s*0;/);
    expect(styles).toMatch(/\.ai-operation-result-card\.is-compact-receipt \.ai-query-recommendation-list\s*\{[^}]*margin-inline:\s*0;/);
    expect(styles).toMatch(/\.ai-recipe-shortage-list\s*\{[^}]*gap:\s*var\(--space-2\);/);
  });

  it('keeps assistant messages aligned with plain replies without extra horizontal body padding on cards or approvals', () => {
    expect(styles).not.toMatch(/\.ai-message-assistant:has\(\.ai-(?:result-card|approval-panel)\)\s*\.ai-message-body\s*\{[^}]*padding:\s*14px 16px 10px;/);
  });

  it('removes redundant header bottom dividers when a bordered list immediately follows', () => {
    expect(styles).toMatch(/\.ai-query-result-card:has\(>\s*\.ai-query-inventory-list,\s*>\s*\.ai-query-recommendation-list\)\s*\.ai-query-card-head\s*\{[^}]*border-bottom:\s*0;/);
  });
});
