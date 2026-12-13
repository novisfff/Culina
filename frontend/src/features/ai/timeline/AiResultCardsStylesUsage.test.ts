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

  it('uses an inline-size container query placed after tablet max-width rules so narrow cards stack cleanly', () => {
    expect(styles).toMatch(/\.ai-query-result-card\s*\{[^}]*container-type:\s*inline-size;[^}]*container-name:\s*ai-query-card;/);
    const tabletMediaIdx = styles.indexOf('@media (max-width: 1023px) {');
    const containerIdx = styles.indexOf('@container ai-query-card (max-width: 520px)');
    expect(tabletMediaIdx).toBeGreaterThan(-1);
    expect(containerIdx).toBeGreaterThan(tabletMediaIdx);
    expect(styles.slice(containerIdx)).toMatch(/@container ai-query-card \(max-width:\s*520px\)\s*\{[\s\S]*?\.ai-query-recommendation \.ai-query-item-action\s*\{[^}]*grid-column:\s*1 \/ -1;/);
  });

  it('renders recipe editor tips counter in normal document flow below the textarea so scrolling never overlaps it', () => {
    const recipeStyles = readFileSync(resolve(__dirname, '../../../styles/03-recipe-workspace.css'), 'utf8');
    const tipsSmallMatch = recipeStyles.match(/\.recipe-editor-tips-field small\s*\{[^}]*\}/);
    expect(tipsSmallMatch).not.toBeNull();
    expect(tipsSmallMatch?.[0]).not.toMatch(/position:\s*absolute/);
    expect(tipsSmallMatch?.[0]).toMatch(/justify-self:\s*end;/);
  });

  it('keeps tablet AI workspace single-column with overlay history drawer and horizontal overflow guards on result cards', () => {
    expect(styles).not.toMatch(/\.ai-main-panel,\s*\.ai-tablet-sidebar-backdrop\s*\{[^}]*display:\s*none;/);
    expect(styles).toMatch(/\.ai-main-panel,\s*\.ai-mobile-page\s*\{[^}]*--floating-menu-bottom-inset:\s*120px;/);
    expect(styles).toMatch(/\.ai-result-card\s*\{[^}]*min-width:\s*0;[^}]*max-width:\s*100%;/);
    expect(styles).toMatch(/\.ai-message-part\s*\{[^}]*min-width:\s*0;/);
    const tabletRangeIdx = styles.indexOf('@media (min-width: 768px) and (max-width: 1023px) {');
    expect(tabletRangeIdx).toBeGreaterThan(-1);
    const tabletSection = styles.slice(tabletRangeIdx);
    expect(tabletSection).toMatch(/\.ai-workspace-shell,\s*\.ai-workspace-shell\.is-collapsed\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\);/);
    expect(tabletSection).toMatch(/\.ai-workspace-shell \.ai-side-panel\s*\{[^}]*position:\s*absolute;/);
    expect(tabletSection).toMatch(/\.ai-tablet-sidebar-backdrop\s*\{[^}]*display:\s*block;/);
    expect(tabletSection).toMatch(/\.ai-sidebar-toggle-btn,\s*\.ai-sidebar-trigger-btn\s*\{[^}]*min-width:\s*var\(--tap-min\);[^}]*min-height:\s*var\(--tap-min\);/);
  });
});
