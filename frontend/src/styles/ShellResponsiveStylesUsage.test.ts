// @vitest-environment node
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

describe('desktop shell responsive styles', () => {
  it('fully collapses the sidebar without loading an individual workspace route', () => {
    const styles = readFileSync(resolve(__dirname, 'shell-responsive.css'), 'utf8');

    expect(styles).toMatch(/\.sidebar-collapsed \.sidebar-label,[\s\S]*?visibility:\s*hidden;/);
    expect(styles).toMatch(/\.sidebar-collapsed \.sidebar-family\s*\{[\s\S]*?max-width:\s*0;/);
    expect(styles).toMatch(/\.sidebar-collapsed \.sidebar-nav-item\s*\{[\s\S]*?width:\s*44px;/);
    expect(styles).toMatch(/\.sidebar-collapsed \.sidebar-user-card\s*\{[\s\S]*?width:\s*44px;/);
  });

  it('keeps sidebar nav and user footer non-overlapping and scrollable on short landscape viewports', () => {
    const styles = readFileSync(resolve(__dirname, 'shell-responsive.css'), 'utf8');

    expect(styles).toMatch(
      /@media\s*\(min-width:\s*768px\)\s*and\s*\(max-height:\s*540px\)\s*\{[\s\S]*?\.sidebar-shell:has\(\.sidebar-notification-center\)\s*\{[\s\S]*?grid-template-rows:\s*auto auto;[\s\S]*?overflow-y:\s*auto;/
    );
    expect(styles).toMatch(
      /\.sidebar-shell:has\(\.sidebar-notification-center \.app-notification-popover\)\s*\{[\s\S]*?overflow:\s*visible;/
    );
  });

  it('covers phone landscape with a full-screen portrait lock without unmounting underlying state', () => {
    const shellStyles = readFileSync(resolve(__dirname, 'shell.css'), 'utf8');

    expect(shellStyles).toMatch(
      /@media\s*\(orientation:\s*landscape\)\s*and\s*\(max-width:\s*991px\)\s*and\s*\(max-height:\s*540px\)\s*and\s*\(hover:\s*none\)\s*and\s*\(pointer:\s*coarse\)\s*\{[\s\S]*?\.app-orientation-lock-portrait\s*\{[\s\S]*?position:\s*fixed;[\s\S]*?inset:\s*0;[\s\S]*?z-index:\s*calc\(var\(--z-mobile-notification\)\s*\+\s*200\);/
    );
    expect(shellStyles).toMatch(
      /\.app-shell\s*>\s*\.app-frame,\s*\.app-shell\s*>\s*\.mobile-bottom-nav\s*\{[\s\S]*?visibility:\s*hidden;/
    );
  });
});
