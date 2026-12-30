// @vitest-environment node
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

describe('Food legacy style cleanup', () => {
  const repoRoot = resolve(__dirname, '../../..');

  it('loads Food domain styles from the lazy route entry', () => {
    const globalStyles = readFileSync(resolve(repoRoot, 'src/styles.css'), 'utf8');
    const routeStyles = readFileSync(resolve(repoRoot, 'src/components/foods/food-route.css'), 'utf8');
    const homeRouteStyles = readFileSync(resolve(repoRoot, 'src/features/home/home-route.css'), 'utf8');
    const eatRouteStyles = readFileSync(resolve(repoRoot, 'src/features/eat/eat-route.css'), 'utf8');
    expect(globalStyles).toContain("@import './components/foods/food-route.css' layer(domain);");
    expect(routeStyles).toContain("@import '../../styles/06-food-detail-overlay.css' layer(domain);");
    expect(routeStyles).toContain("@import '../../styles/06-food-workspace.css' layer(domain);");
    expect(homeRouteStyles).toContain("@import '../../styles/06-food-detail-overlay.css' layer(domain);");
    expect(eatRouteStyles).toContain("@import '../../styles/06-food-detail-overlay.css' layer(domain);");
  });

  it('does not hide recipe or shopping action buttons from food mobile rules', () => {
    const foodStyles = readFileSync(resolve(repoRoot, 'src/styles/06-food-workspace.css'), 'utf8');
    const compatibilityStyles = readFileSync(resolve(repoRoot, 'src/styles/compatibility-responsive.css'), 'utf8');

    expect(compatibilityStyles).toContain(':is(.mobile-food-page, .mobile-recipe-page');
    expect(foodStyles).not.toMatch(/\.recipe-(create-button|discovery-card-hit|plan-add-button|shopping-add-button)[\s\S]{0,500}\.mobile-dashboard-page/);
    expect(foodStyles).not.toMatch(/\.shopping-work-row-primary-action[\s\S]{0,500}\.mobile-dashboard-page/);
  });

  it('lets shared modal footers own food scene form action layout', () => {
    const overlayStyles = readFileSync(resolve(repoRoot, 'src/styles/05-workspace-overlays.css'), 'utf8');

    expect(overlayStyles).toContain('.food-scene-form-actions .solid-button');
    expect(overlayStyles).not.toContain('.food-scene-form-actions {\n  display: flex;');
    expect(overlayStyles).not.toContain('.food-scene-form-actions .ui-form-actions-row');
    expect(overlayStyles).not.toContain('.food-scene-form-actions .ui-form-actions-spacer');
  });

  it('uses the shared form action layout for quick meal footer buttons', () => {
    const foodStyles = readFileSync(resolve(repoRoot, 'src/styles/06-food-workspace.css'), 'utf8');
    const foodDetailStyles = readFileSync(resolve(repoRoot, 'src/styles/06-food-detail-overlay.css'), 'utf8');

    expect(foodDetailStyles).toContain('.food-quick-meal-modal.workspace-modal');
    expect(foodDetailStyles).toContain('.food-quick-meal-date-strip');
    expect(foodDetailStyles).toContain('.food-quick-meal-segments');
    expect(foodStyles).not.toContain('.food-quick-meal-actions .ui-form-actions-row');
    expect(foodStyles).not.toContain('.food-quick-meal-actions .ui-form-actions-spacer');
    expect(foodStyles).not.toContain('.food-quick-meal-actions .solid-button');
  });

  it('keeps food detail action layout unified in the sticky overlay footer', () => {
    const foodDetailStyles = readFileSync(resolve(repoRoot, 'src/styles/06-food-detail-overlay.css'), 'utf8');

    expect(foodDetailStyles).toContain('.food-detail-drawer > .workspace-overlay-footer .food-detail-actions .ui-form-actions-row');
    expect(foodDetailStyles).not.toContain('.food-detail-actions-mobile');
    expect(foodDetailStyles).not.toContain('.food-detail-actions {\n  width: 100%;');
  });

  it('keeps food card primary and icon actions at the same visual height', () => {
    const foodStyles = readFileSync(resolve(repoRoot, 'src/styles/06-food-workspace.css'), 'utf8');

    expect(foodStyles).toMatch(/\.food-card-actions \.food-card-primary-action \{[^}]*height: 36px;[^}]*min-height: 36px;[^}]*padding-block: 0;/);
  });

  it('keeps the desktop food detail information dense, tabbed, and the quick record block compact', () => {
    const detailSource = readFileSync(resolve(repoRoot, 'src/components/foods/FoodDetailDrawer.tsx'), 'utf8');
    const foodDetailStyles = readFileSync(resolve(repoRoot, 'src/styles/06-food-detail-overlay.css'), 'utf8');

    expect(detailSource).toContain('food-detail-quick-section');
    expect(detailSource).toContain('food-detail-tabs');
    expect(foodDetailStyles).toMatch(/\.food-detail-metric-matrix \{[^}]*grid-template-columns: repeat\(2, minmax\(0, 1fr\)\);/);
    expect(foodDetailStyles).toMatch(/\.food-detail-quick-section \{[^}]*padding: 12px 14px;[^}]*gap: 8px;/);
  });

  it('keeps a visible gap between desktop food detail sections', () => {
    const foodDetailStyles = readFileSync(resolve(repoRoot, 'src/styles/06-food-detail-overlay.css'), 'utf8');

    expect(foodDetailStyles).toMatch(/\.food-detail-drawer > \.workspace-overlay-body \{[^}]*display: grid;[^}]*gap: 12px;/);
  });

  it('keeps food scene cover ratio in overlay styles instead of generic food media fallbacks', () => {
    const overlayStyles = readFileSync(resolve(repoRoot, 'src/styles/05-workspace-overlays.css'), 'utf8');
    const foodStyles = readFileSync(resolve(repoRoot, 'src/styles/06-food-workspace.css'), 'utf8');

    expect(overlayStyles).toContain('.food-scene-cover-preview {');
    expect(overlayStyles).toContain('aspect-ratio: 4 / 3;');
    expect(foodStyles).not.toContain('.food-scene-cover-preview');
  });

  it('keeps ImageComposer overrides scoped to the food workspace', () => {
    const foodStyles = readFileSync(resolve(repoRoot, 'src/styles/06-food-workspace.css'), 'utf8');

    expect(foodStyles).toContain('.food-workspace .image-composer-workspace-inline');
    expect(foodStyles).toContain('.food-workspace .image-composer-primary-dropzone');
    expect(foodStyles).toContain('.food-workspace .image-composer-result-media');
    expect(foodStyles).toContain('.food-workspace .image-composer-result-placeholder');
    expect(foodStyles).not.toMatch(/(?:^|\n)\s*\.image-composer-/);
  });

  it('does not let the recipe copy typography override its cover placeholder layout', () => {
    const foodStyles = readFileSync(resolve(repoRoot, 'src/styles/06-food-workspace.css'), 'utf8');

    expect(foodStyles).toContain('.food-editor-recipe-copy span,');
    expect(foodStyles).not.toContain('.food-editor-recipe-card span,');
    expect(foodStyles).not.toMatch(/\.food-editor-recipe-card span\s*\{/);
  });

  it('keeps the food editor responsive rules in the food domain', () => {
    const foodStyles = readFileSync(resolve(repoRoot, 'src/styles/06-food-workspace.css'), 'utf8');
    const mobileStyles = readFileSync(resolve(repoRoot, 'src/styles/food-responsive.css'), 'utf8');

    expect(foodStyles).toContain('.food-editor-recipe-action');
    expect(foodStyles).toContain('.food-editor-usage-panel');
    expect(foodStyles).toContain('.food-editor-recipe-progress');
    expect(mobileStyles).toContain('.food-editor-modal .food-editor-recipe-action');
    expect(mobileStyles).toContain('.food-editor-modal .food-editor-recipe-progress');
    expect(mobileStyles).toContain('.food-editor-modal > .workspace-overlay-footer .ui-form-actions-secondary');
    expect(mobileStyles).toContain('.food-editor-modal > .workspace-overlay-footer .ui-form-actions-primary');
    expect(mobileStyles).toMatch(/\.food-editor-modal \.food-editor-focus-head \{[^}]*display: grid;[^}]*grid-template-columns: minmax\(0, 1fr\) auto;/);
    expect(mobileStyles).toMatch(/\.food-editor-modal \.food-editor-focus-head \.badge \{[^}]*min-width: max-content;[^}]*white-space: nowrap;/);
  });

  it('uses the canonical large modal width for the desktop food editor', () => {
    const foodStyles = readFileSync(resolve(repoRoot, 'src/styles/06-food-workspace.css'), 'utf8');
    const editorRule = foodStyles.match(/\.food-editor-modal\.workspace-modal \{([^}]*)\}/)?.[1] ?? '';

    expect(editorRule).not.toContain('1120px');
    expect(editorRule).not.toContain('width:');
  });

  it('does not keep obsolete food filter toolbar action overrides', () => {
    const foodSource = readFileSync(resolve(repoRoot, 'src/components/foods/FoodLibraryFilters.tsx'), 'utf8');
    const foodStyles = readFileSync(resolve(repoRoot, 'src/styles/06-food-workspace.css'), 'utf8');
    const foodDetailStyles = readFileSync(resolve(repoRoot, 'src/styles/06-food-detail-overlay.css'), 'utf8');

    expect(foodSource).toContain('food-library-head-actions');
    expect(foodSource).toContain('food-library-search-row');
    expect(foodStyles).toContain('.food-library-head-actions');
    expect(foodStyles).toMatch(/\.food-library-search-row \{\s*display: grid;\s*grid-template-columns: minmax\(0, 1fr\) auto;/);
    expect(foodStyles).toMatch(/\.food-library-head-actions \{[^}]*flex-wrap: nowrap;[^}]*white-space: nowrap;/);
    expect(foodDetailStyles).toMatch(/@media \(min-width: 768px\) \{[\s\S]*?\.workspace-drawer\.food-detail-drawer[\s\S]*?grid-template-columns: repeat\(3, minmax\(0, 1fr\)\);[\s\S]*?grid-column: auto;/);
    expect(foodStyles).not.toContain('.food-filter-shell .workspace-toolbar-actions');
  });

  it('keeps mobile scene cards equal-height with single-line adaptive title tiers', () => {
    const mobileViewSource = readFileSync(resolve(repoRoot, 'src/components/foods/FoodMobileView.tsx'), 'utf8');
    const mobileStyles = readFileSync(resolve(repoRoot, 'src/styles/food-responsive.css'), 'utf8');

    expect(mobileViewSource).toContain('data-title-density={titleDensity}');
    expect(mobileStyles).toMatch(/\.mobile-food-scene-grid button \{[^}]*height: 118px;[^}]*grid-template-columns: minmax\(0, 1fr\);/);
    expect(mobileStyles).toMatch(/\.mobile-food-scene-grid strong,\s*\.mobile-food-scene-grid small \{[^}]*white-space: nowrap;[^}]*overflow: hidden;[^}]*text-overflow: ellipsis;/);
    expect(mobileStyles).toContain('.mobile-food-scene-grid strong[data-title-density="compact"]');
    expect(mobileStyles).toContain('.mobile-food-scene-grid strong[data-title-density="dense"]');
  });

  it('loads 13-meal-composer styles on Eat, Food, and Ingredient routes and prevents mobile date strip clipping', () => {
    const eatRouteStyles = readFileSync(resolve(repoRoot, 'src/features/eat/eat-route.css'), 'utf8');
    const foodRouteStyles = readFileSync(resolve(repoRoot, 'src/components/foods/food-route.css'), 'utf8');
    const ingredientRouteStyles = readFileSync(resolve(repoRoot, 'src/components/ingredients/ingredient-route.css'), 'utf8');
    const composerStyles = readFileSync(resolve(repoRoot, 'src/styles/13-meal-composer.css'), 'utf8');

    expect(eatRouteStyles).toContain("@import '../../styles/13-meal-composer.css' layer(domain);");
    expect(foodRouteStyles).toContain("@import '../../styles/13-meal-composer.css' layer(domain);");
    expect(ingredientRouteStyles).toContain("@import '../../styles/13-meal-composer.css' layer(domain);");
    expect(composerStyles).toContain('scroll-padding-inline: var(--space-1);');
    expect(composerStyles).not.toContain('margin-right: calc(var(--space-5) * -1);');
  });

  it('keeps mobile overlay footers on the canonical 6-column grid so 3-button drawers align cleanly', () => {
    const overlayStyles = readFileSync(resolve(repoRoot, 'src/styles/05-workspace-overlays.css'), 'utf8');
    const mobileFoodStyles = readFileSync(resolve(repoRoot, 'src/styles/food-responsive.css'), 'utf8');

    expect(overlayStyles).toMatch(
      /\.workspace-overlay-root \.workspace-drawer > \.workspace-overlay-footer \.ui-form-actions-row \{[^}]*grid-template-columns: repeat\(6, minmax\(0, 1fr\)\);/,
    );
    expect(mobileFoodStyles).toContain('.workspace-overlay-root .food-detail-drawer > .workspace-overlay-footer .food-detail-actions .ui-form-actions-row');
    expect(mobileFoodStyles).not.toContain('.food-detail-drawer.workspace-drawer > .workspace-overlay-head > .workspace-overlay-close');
  });
});
