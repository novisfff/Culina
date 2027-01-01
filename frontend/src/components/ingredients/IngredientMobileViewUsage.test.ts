// @vitest-environment node
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { buildMobileIngredientCardTags } from './IngredientMobileView';

const sourcePath = resolve(__dirname, 'IngredientMobileView.tsx');

describe('IngredientMobileView shared overlay usage', () => {
  it('keeps the compact mobile quick action labels and stable icons', () => {
    const mobileSource = readFileSync(sourcePath, 'utf8');
    const mobileCss = readFileSync(resolve(__dirname, '../../styles/ingredients-responsive.css'), 'utf8');

    expect(mobileSource).toContain('快速盘点');
    expect(mobileSource).toContain('快速入库');
    expect(mobileSource).toContain('加采购');
    expect(mobileSource).not.toContain('快速加入库存');
    expect(mobileSource).not.toContain('加入采购清单\n          </button>');
    expect(mobileCss).toMatch(
      /\.mobile-ingredient-primary svg,[\s\S]*?\.mobile-ingredient-section-head svg\s*\{[^}]*flex:\s*0 0 18px;/s,
    );
  });

  it('keeps the priority card vertically compact on mobile', () => {
    const mobileCss = readFileSync(resolve(__dirname, '../../styles/ingredients-responsive.css'), 'utf8');

    expect(mobileCss).toMatch(
      /#mobile-ingredient-priority\.mobile-ingredient-panel \{[^}]*gap: var\(--space-3\);[^}]*padding-block: var\(--space-4\);/s,
    );
    expect(mobileCss).toMatch(
      /#mobile-ingredient-priority \.mobile-ingredient-priority-body \{[^}]*gap: var\(--space-2\);[^}]*padding: var\(--space-3\);/s,
    );
    expect(mobileCss).toMatch(
      /#mobile-ingredient-priority \.mobile-ingredient-priority-body p \{[^}]*min-height: 0;[^}]*-webkit-line-clamp: 1;/s,
    );
  });

  it('keeps the mobile page within the padded app viewport', () => {
    const mobileCss = readFileSync(resolve(__dirname, '../../styles/ingredients-responsive.css'), 'utf8');
    const workspaceRule = mobileCss.match(/\.ingredients-workspace:has\(\.mobile-ingredient-page\)\s*\{([^}]*)\}/s)?.[1] ?? '';
    const pageRule = mobileCss.match(/\.mobile-ingredient-page\s*\{([^}]*)\}/s)?.[1] ?? '';

    expect(workspaceRule).toContain('width: 100%');
    expect(workspaceRule).toContain('min-width: 0');
    expect(workspaceRule).toContain('max-width: 100%');
    expect(pageRule).toContain('min-width: 0');
    expect(pageRule).toContain('max-width: 100%');
  });

  it('uses the shared overlay frame for the mobile shopping drawer', () => {
    const source = readFileSync(sourcePath, 'utf8');

    expect(source).toContain('WorkspaceOverlayFrame');
    expect(source).toContain('rootClassName="ingredient-workspace-overlay-root mobile-ingredient-shopping-drawer-root"');
    expect(source).toContain('backdropClassName="mobile-ingredient-shopping-drawer-backdrop"');
    expect(source).toContain('closeOnBackdrop={!props.isUpdatingShopping}');
    expect(source).toContain('OperationLoadingOverlay');
    expect(source).toContain('买回并加库存');
    expect(source).toContain('mobile-ingredient-shopping-drawer-linked-entry');
    expect(source).not.toContain('mobile-ingredient-shopping-drawer-tags');
    expect(source).not.toContain(
      'className="workspace-overlay-root ingredient-workspace-overlay-root mobile-ingredient-shopping-drawer-root"',
    );
    expect(source).not.toContain(
      'className="workspace-overlay-backdrop mobile-ingredient-shopping-drawer-backdrop"',
    );
  });

  it('mobile ingredient page mixes ready food stock into inventory library', () => {
    const mobileSource = readFileSync(sourcePath, 'utf8');
    const mobileCss = readFileSync(resolve(__dirname, '../../styles/ingredients-responsive.css'), 'utf8');
    expect(mobileSource).toContain('mobileFoodStockItems');
    expect(mobileSource).toContain("type: 'food'");
    expect(mobileSource).toContain('mobile-ingredient-food-card');
    expect(mobileSource).toContain('mobile-ingredient-food-action-primary');
    expect(mobileSource).toContain('mobile-ingredient-food-action-secondary');
    expect(mobileCss).toContain('.mobile-ingredient-food-card.is-pending .mobile-ingredient-library-actions');
    expect(mobileCss).toContain('grid-template-columns: repeat(2, minmax(0, 1fr));');
    expect(mobileCss).toContain('.mobile-ingredient-food-action-primary');
    expect(mobileSource).toContain('ariaLabel="搜索库存"');
    expect(mobileSource).toContain('ariaLabel="库存筛选"');
    expect(mobileSource).toContain('MOBILE_INVENTORY_ENTRY_FILTER_OPTIONS');
    expect(mobileSource).toContain('MOBILE_INVENTORY_QUICK_FILTER_OPTIONS');
    expect(mobileSource).toContain("label: '有库存'");
    expect(mobileSource).toContain("label: '需要补充'");
    expect(mobileSource).toContain("label: '食材'");
    expect(mobileSource).toContain("label: '食物'");
    expect(mobileSource).toContain("label: '调料'");
    expect(mobileSource).toContain("label: '提醒'");
    expect(mobileSource).toContain("label: '临期'");
    expect(mobileSource).toContain('mobile-ingredient-inventory-status-filter');
    expect(mobileSource).toContain('mobile-ingredient-inventory-quick-filter');
    expect(mobileSource).toContain('handleMobileQuickFilterChange');
    expect(mobileSource).toContain("props.setMobileStorageFocus('all')");
    expect(mobileSource).toContain("props.setMobileInventoryEntryFilter('all')");
    expect(mobileSource).toContain('<h2>');
    expect(mobileSource).toContain('库存');
    expect(mobileSource).toContain('扣减');
    expect(mobileSource).toContain('补库存');
    expect(mobileSource).toContain('isPendingFoodStockItem(item)');
    expect(mobileSource).toContain('{!isPending ? (');
    expect(mobileSource).toContain('const shouldShowFoodShoppingAction = isPending;');
    expect(mobileSource).toContain('{shouldShowFoodShoppingAction ? (');
    expect(mobileSource).toContain('const priorityRows = props.mobilePriorityRows;');
    expect(mobileSource).toContain('const priorityItemCount = priorityRows.length;');
    expect(mobileSource).toContain('const hasPriorityItems = priorityItemCount > 0;');
    expect(mobileSource).toContain('<h2>今天需要处理 <span>{priorityItemCount} 项</span></h2>');
    expect(mobileSource).toContain('data-action-group-id={group.id}');
    expect(mobileSource).toContain('buildPriorityGroupStatus(group)');
    expect(mobileSource).toContain('当前没有需要优先处理的食材');
    expect(mobileSource).not.toContain('mobile-food-stock-strip');
    expect(mobileSource).not.toContain('aria-label="成品速食库存"');

    const workspaceSource = [
      readFileSync(resolve(__dirname, 'IngredientWorkspace.tsx'), 'utf8'),
      readFileSync(resolve(__dirname, 'useIngredientWorkspaceSearch.ts'), 'utf8'),
    ].join('\n');
    expect(workspaceSource).toContain("unifiedInventoryItems.filter((item) => item.source_type === 'food')");
    expect(workspaceSource).not.toContain("() => filteredUnifiedInventoryItems.filter((item) => item.source_type === 'food')");
  });

  it('opens inventory action dialog for any expiry priority group, not only expired batches', () => {
    const mobileSource = readFileSync(sourcePath, 'utf8');
    // Primary action for non-low-stock priority rows always opens the shared action dialog.
    expect(mobileSource).toContain('props.openDestroyExpiredOverlay(group.ingredientId)');
    // Must not gate priority primary action on expiredBatchCount > 0.
    expect(mobileSource).not.toContain('group.expiredBatchCount > 0');
  });

  it('keeps mobile inventory grid cards equal-height with bottom-aligned actions and deduplicated status tags', () => {
    const mobileCss = readFileSync(resolve(__dirname, '../../styles/ingredients-responsive.css'), 'utf8');
    const desktopCss = readFileSync(resolve(__dirname, '../../styles/04-ingredients-workspace.css'), 'utf8');

    expect(mobileCss).toMatch(/\.mobile-ingredient-library-card\s*\{[^}]*display:\s*flex;[^}]*flex-direction:\s*column;[^}]*height:\s*100%;/s);
    expect(mobileCss).toMatch(/\.mobile-ingredient-library-body\s*\{[^}]*flex:\s*1 1 auto;[^}]*display:\s*flex;[^}]*flex-direction:\s*column;/s);
    expect(mobileCss).toMatch(/\.mobile-ingredient-library-actions\s*\{[^}]*margin-top:\s*auto;/s);
    expect(desktopCss).toMatch(/\.ingredients-inventory-mixed-grid > \.inventory-ingredient-card \.ingredient-work-card-toggle\s*\{[^}]*align-content:\s*start;/s);

    // Presence-only unstocked ingredient (e.g. 紫草) should not repeat 未确认 twice.
    expect(
      buildMobileIngredientCardTags({
        isArchived: false,
        statusLabel: '还没有可用库存',
        inventorySummaryLine: '未确认',
        confirmationLabel: '尚未确认',
      }),
    ).toEqual({
      statusTag: '无库存',
      quantityTag: '',
      confirmationTag: '未确认',
    });

    // Quantity-tracked unstocked ingredient (e.g. 紫皮大蒜 / 紫苏叶) should not show both 还没有可用库存 and 还没有库存.
    expect(
      buildMobileIngredientCardTags({
        isArchived: false,
        statusLabel: '还没有可用库存',
        inventorySummaryLine: '还没有库存',
        confirmationLabel: '未确认库存',
      }),
    ).toEqual({
      statusTag: '无库存',
      quantityTag: '',
      confirmationTag: '未确认',
    });

    // Stocked ingredient keeps distinct status, quantity, and confirmation tags.
    expect(
      buildMobileIngredientCardTags({
        isArchived: false,
        statusLabel: '临期',
        inventorySummaryLine: '2 把',
        confirmationLabel: '已确认',
      }),
    ).toEqual({
      statusTag: '临期',
      quantityTag: '2 把',
      confirmationTag: '已确认',
    });
  });

  it('unifies mobile metrics and quick actions into a single workbench card without redundant header summary', () => {
    const mobileSource = readFileSync(sourcePath, 'utf8');
    const mobileCss = readFileSync(resolve(__dirname, '../../styles/ingredients-responsive.css'), 'utf8');

    expect(mobileSource).toContain('className="mobile-ingredient-workbench"');
    expect(mobileSource).not.toContain('mobile-ingredient-hero-summary');
    expect(mobileCss).toContain('.mobile-ingredient-workbench');
    expect(mobileCss).toContain('.mobile-ingredient-workbench .mobile-ingredient-actions');
  });

});
