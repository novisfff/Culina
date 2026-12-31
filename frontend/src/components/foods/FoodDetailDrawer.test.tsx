// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Food, MealType, Recipe } from '../../api/types';
import { FoodDetailDrawer } from './FoodDetailDrawer';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

function attachRoot() {
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  return container;
}

function buildFood(): Food {
  return {
    id: 'food-1',
    family_id: 'family-1',
    name: '番茄炒蛋',
    type: 'selfMade',
    category: '家常菜',
    flavor_tags: [],
    scene_tags: ['工作日晚餐'],
    suitable_meal_types: ['dinner'],
    source_name: '',
    purchase_source: '',
    scene: '',
    images: [],
    notes: '',
    routine_note: '适合晚餐',
    stock_unit: '份',
    storage_location: '',
    favorite: false,
    recipe_id: 'recipe-1',
    row_version: 1,
    created_at: '2026-07-07T00:00:00Z',
    updated_at: '2026-07-07T00:00:00Z',
  };
}

function buildRecipe(): Recipe {
  return {
    id: 'recipe-1',
    family_id: 'family-1',
    title: '番茄炒蛋',
    servings: 2,
    prep_minutes: 12,
    difficulty: 'easy',
    ingredient_items: [],
    steps: [],
    tips: '',
    scene_tags: ['工作日晚餐'],
    images: [],
    cook_logs: [],
    row_version: 1,
    created_at: '2026-07-07T00:00:00Z',
    updated_at: '2026-07-07T00:00:00Z',
  };
}

function findButtons(view: HTMLElement, text: string) {
  return Array.from(view.querySelectorAll<HTMLButtonElement>('button')).filter((button) =>
    button.textContent?.includes(text),
  );
}

function expectButtonsDisabled(view: HTMLElement, text: string) {
  const buttons = findButtons(view, text);
  expect(buttons.length).toBeGreaterThan(0);
  expect(buttons.every((button) => button.disabled)).toBe(true);
}

function renderDrawer(options: { isQuickAdding?: boolean } = {}) {
  const onClose = vi.fn();
  const view = attachRoot();
  act(() => {
    root?.render(
      <FoodDetailDrawer
        food={buildFood()}
        audienceText="适合全家"
        cover={null}
        coverAsset={null}
        detailMealOptions={[{ value: 'dinner' as MealType, label: '晚餐' }]}
        expiry={null}
        factRows={[{ label: '餐别', value: '晚餐' }]}
        history={[]}
        inventoryConfirmation={null}
        isOutsideFood={false}
        isQuickAdding={options.isQuickAdding}
        isReadyLikeFood={false}
        normalizedType="selfMade"
        recipe={buildRecipe()}
        relation={{
          linkedRecipeCard: null,
          lastMealLog: null,
          relationFacts: [],
          shortagePreview: [],
          summary: '已有菜谱',
          detail: '所有食材均有库存。',
        }}
        status={{ label: '可安排', detail: '适合今天', tone: 'ready' }}
        usage={{ count: 0, last: null }}
        getDefaultMealType={() => 'dinner'}
        getPrimaryFoodActionLabel={() => '记一餐'}
        getRepurchaseLabel={() => '适合复吃'}
        getSecondaryFoodActionLabel={() => '编辑食物'}
        getSceneTags={(food) => food.scene_tags ?? []}
        onClose={onClose}
        onOpenPlanDialog={vi.fn()}
        onStartCook={vi.fn()}
        onEditRecipe={vi.fn()}
        onQuickAdd={vi.fn()}
        onEdit={vi.fn()}
        resolveAssetUrl={(url) => url}
        overlayRootClassName="food-workspace-overlay-root"
      />,
    );
  });
  return { onClose, view };
}

describe('FoodDetailDrawer', () => {
  it('uses the shared food overlay frame with a unified sticky footer and closes when idle', () => {
    const { onClose, view } = renderDrawer();

    expect(view.querySelector('.workspace-overlay-root.food-workspace-overlay-root')).not.toBeNull();
    expect(view.querySelector('.food-detail-drawer')).not.toBeNull();
    expect(view.querySelector('.workspace-overlay-footer .food-detail-actions-footer')).not.toBeNull();
    expect(view.querySelector('.food-detail-actions-mobile')).toBeNull();
    expect(view.textContent).toContain('番茄炒蛋');
    expect(view.querySelectorAll('.food-detail-actions-footer .ui-form-actions-row > button')).toHaveLength(3);
    expect(view.textContent).not.toContain('完整记一餐');

    act(() => view.querySelector<HTMLDivElement>('.workspace-overlay-backdrop')?.click());
    act(() => view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.click());

    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('uses danger tone for expired foods, warning tone for empty facts, and avoids duplicate ready-made facts', () => {
    const expiredFood: Food = {
      ...buildFood(),
      id: 'food-expired',
      name: '全脂鲜奶',
      type: 'readyMade',
      recipe_id: null,
      stock_quantity: 1,
      stock_unit: '盒',
      expiry_date: '2026-07-01',
    };
    const view = attachRoot();
    act(() => {
      root?.render(
        <FoodDetailDrawer
          food={expiredFood}
          audienceText="家庭常备"
          detailMealOptions={[{ value: 'breakfast', label: '早餐' }]}
          expiry="已过期 2 天"
          factRows={[
            { label: '库存', value: '1 盒' },
            { label: '备注', value: '   ' },
          ]}
          history={[]}
          inventoryConfirmation={null}
          isOutsideFood={false}
          isReadyLikeFood
          normalizedType="readyMade"
          recipe={null}
          relation={{
            linkedRecipeCard: null,
            lastMealLog: null,
            relationFacts: [],
            shortagePreview: [],
            summary: '',
            detail: '',
          }}
          status={{ label: '已过期', detail: '已过期 2 天', tone: 'danger' }}
          usage={{ count: 0, last: null }}
          getDefaultMealType={() => 'breakfast'}
          getPrimaryFoodActionLabel={() => '记一餐'}
          getRepurchaseLabel={() => '想再吃'}
          getSecondaryFoodActionLabel={() => '编辑食物'}
          getSceneTags={() => []}
          onClose={vi.fn()}
          onOpenPlanDialog={vi.fn()}
          onStartCook={vi.fn()}
          onEditRecipe={vi.fn()}
          onQuickAdd={vi.fn()}
          onEdit={vi.fn()}
          resolveAssetUrl={(url) => url}
          overlayRootClassName="food-workspace-overlay-root"
        />,
      );
    });

    expect(view.querySelector('.food-card-status.tone-danger')).not.toBeNull();
    const matrixCells = Array.from(view.querySelectorAll<HTMLElement>('.food-detail-matrix-cell'));
    const expiryFact = matrixCells.find((item) => item.textContent?.includes('到期日期'));
    expect(expiryFact?.classList.contains('tone-danger')).toBe(true);
    const emptyFact = matrixCells.find((item) => item.textContent?.includes('备注'));
    expect(emptyFact?.classList.contains('tone-warning')).toBe(true);
    // Ready-made detail section should not duplicate 库存
    const stockFactCount = matrixCells.filter((item) => item.querySelector('.food-detail-matrix-label')?.textContent === '库存').length;
    expect(stockFactCount).toBe(1);
    // Ready-made foods without recipe collapse to 2 tabs (概览 / 记录)
    expect(view.querySelectorAll('[role="tab"]')).toHaveLength(2);
  });

  it('keeps the drawer open and locks detail actions while quick adding', () => {
    const { onClose, view } = renderDrawer({ isQuickAdding: true });

    expectButtonsDisabled(view, '处理中…');
    expectButtonsDisabled(view, '编辑食物');
    expectButtonsDisabled(view, '加入餐食计划');
    expectButtonsDisabled(view, '编辑菜谱');
    expectButtonsDisabled(view, '+ 晚餐');

    act(() => view.querySelector<HTMLDivElement>('.workspace-overlay-backdrop')?.click());
    act(() => view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.click());

    expect(onClose).not.toHaveBeenCalled();
  });

  it('keeps the sticky header compact, hides unset repurchase noise, and renders long escaped notes in a collapsible card', () => {
    const longFood: Food = {
      ...buildFood(),
      id: 'food-tofu',
      name: '家常豆腐',
      routine_note: '',
      scene_tags: ['家常下饭', '快手菜'],
      notes: [
        '1. 煎豆腐不粘不碎秘诀：空锅大火烤至冒烟且中间发白，多加食用油转锅润透烧冒烟再转中火；逐块下锅防崩油烫伤。',
        '2. 调味核心：1勺郫县豆瓣酱一定要剁碎成细末并用最小火炒透出红油；2/3平勺白糖不可省。',
        '3. 勾芡要点：淀粉水必须抄底搅匀，保持大火分两次淋入推炒。',
        '4. 食用建议：连豆腐带浓芡汁拌大米饭最香。',
        '来源：抖音博主「村驴」《家常小炒》合集，原视频：https://www.douyin.com/video/7472954108231942',
      ].join('\\n'),
    };
    const view = attachRoot();
    act(() => {
      root?.render(
        <FoodDetailDrawer
          food={longFood}
          audienceText="适合全家"
          cover={null}
          coverAsset={null}
          detailMealOptions={[{ value: 'dinner' as MealType, label: '晚餐' }]}
          expiry={null}
          factRows={[{ label: '餐别', value: '晚餐' }]}
          history={[]}
          inventoryConfirmation={null}
          isOutsideFood={false}
          isReadyLikeFood={false}
          normalizedType="selfMade"
          recipe={buildRecipe()}
          relation={{
            linkedRecipeCard: null,
            lastMealLog: null,
            relationFacts: [],
            shortagePreview: [],
            summary: '已有菜谱',
            detail: '所有食材均有库存。',
          }}
          status={{ label: '可安排', detail: '适合今天', tone: 'ready' }}
          usage={{ count: 0, last: null }}
          getDefaultMealType={() => 'dinner'}
          getPrimaryFoodActionLabel={() => '记一餐'}
          getRepurchaseLabel={() => '还没有选择'}
          getSecondaryFoodActionLabel={() => '编辑食物'}
          getSceneTags={(food) => food.scene_tags ?? []}
          onClose={vi.fn()}
          onOpenPlanDialog={vi.fn()}
          onStartCook={vi.fn()}
          onEditRecipe={vi.fn()}
          onQuickAdd={vi.fn()}
          onEdit={vi.fn()}
          resolveAssetUrl={(url) => url}
          overlayRootClassName="food-workspace-overlay-root"
        />,
      );
    });

    const headerSubtle = view.querySelector<HTMLElement>('.food-detail-subtitle');
    expect(headerSubtle?.textContent).toBe('适合晚餐');
    expect(headerSubtle?.textContent).not.toContain('煎豆腐不粘不碎秘诀');
    expect(view.querySelector('.food-detail-eyebrow-row')?.textContent).not.toContain('还没有选择');

    const notesSection = view.querySelector<HTMLElement>('.food-detail-notes-section');
    expect(notesSection).not.toBeNull();
    expect(notesSection?.textContent).not.toContain('\\n');
    expect(notesSection?.querySelectorAll('.food-detail-note-item')).toHaveLength(4);
    expect(notesSection?.querySelector<HTMLAnchorElement>('.food-detail-note-link')?.href).toBe(
      'https://www.douyin.com/video/7472954108231942',
    );

    const notesBody = notesSection?.querySelector<HTMLElement>('.food-detail-notes-body');
    const toggle = notesSection?.querySelector<HTMLButtonElement>('.food-detail-notes-toggle');
    expect(notesBody?.classList.contains('is-collapsed')).toBe(true);
    expect(toggle?.textContent).toContain('展开全部备注');

    act(() => toggle?.click());
    expect(notesBody?.classList.contains('is-collapsed')).toBe(false);
    expect(toggle?.textContent).toContain('收起备注');
  });

  it('switches tabs via tablist and decision strip CTA, orders missing ingredients first, and supports photo lightbox preview', () => {
    const onClose = vi.fn();
    const view = attachRoot();
    const linkedRecipe: Recipe = {
      ...buildRecipe(),
      title: '酱炒韭菜鸡蛋',
      ingredient_items: [
        { id: 'ri-oil', ingredient_id: 'ing-oil', ingredient_name: '食用油', quantity: 1, unit: '瓶', note: '' },
        { id: 'ri-chive', ingredient_id: 'ing-chive', ingredient_name: '韭菜', quantity: 300, unit: 'g', note: '' },
      ],
      steps: [
        {
          id: 's1',
          title: '大火快炒',
          text: '韭菜大火快炒 1 分钟',
          summary: '韭菜大火快炒 1 分钟',
          estimated_minutes: 3,
          tip: '锅要烧热再下韭菜',
          key_points: [],
        },
      ],
    };
    const chiveIngredient = {
      id: 'ing-chive',
      family_id: 'family-1',
      name: '韭菜',
      category: '蔬菜',
      default_unit: 'g',
      unit_conversions: [],
      quantity_tracking_mode: 'track_quantity' as const,
      default_storage: '冷藏',
      default_expiry_mode: 'none' as const,
      notes: '',
      image: {
        id: 'media-chive',
        name: 'chive-thumb.jpg',
        alt: '韭菜',
        url: '/media/chive-thumb.jpg',
        source: 'upload' as const,
        created_at: '2026-12-28T00:00:00Z',
        is_cover: true,
        variants: {},
      },
      row_version: 1,
      created_at: '2026-12-28T00:00:00Z',
      updated_at: '2026-12-28T00:00:00Z',
    };
    const oilIngredient = {
      ...chiveIngredient,
      id: 'ing-oil',
      name: '食用油',
      category: '调料',
      default_unit: '瓶',
      image: null,
    };

    act(() => {
      root?.render(
        <FoodDetailDrawer
          food={{ ...buildFood(), name: '酱炒韭菜鸡蛋' }}
          audienceText="最近记录里最多 2 位成员一起吃"
          cover="/media/chive-egg.jpg"
          coverAsset={null}
          detailMealOptions={[{ value: 'lunch' as MealType, label: '午餐' }, { value: 'dinner' as MealType, label: '晚餐' }]}
          expiry={null}
          factRows={[]}
          history={[]}
          inventoryConfirmation={null}
          isOutsideFood={false}
          isReadyLikeFood={false}
          normalizedType="selfMade"
          recipe={linkedRecipe}
          relation={{
            linkedRecipeCard: {
              recipe: linkedRecipe,
              availability: 'missing',
              availabilityKnown: true,
              availabilityLabel: '缺少 1 种食材',
              availabilityDetail: '缺少 韭菜 300 g',
              availabilityScore: 0.5,
              shortages: [
                {
                  ingredientId: 'ing-chive',
                  ingredientName: '韭菜',
                  requiredQuantity: 300,
                  availableQuantity: 0,
                  missingQuantity: 300,
                  unit: 'g',
                  shortageType: 'quantity',
                },
              ],
              ingredientAvailability: [
                { item: linkedRecipe.ingredient_items[0], ingredient: oilIngredient, ready: true, requiredQuantity: 1, availableQuantity: 1, missingQuantity: 0, unit: '瓶' },
                { item: linkedRecipe.ingredient_items[1], ingredient: chiveIngredient, ready: false, requiredQuantity: 300, availableQuantity: 0, missingQuantity: 300, unit: 'g', shortageType: 'quantity' },
              ],
              ingredientPreview: ['食用油', '韭菜'],
              hiddenIngredientCount: 0,
              linkedFood: null,
              mealUsageCount: 1,
              lastUsedAt: null,
              searchText: '酱炒韭菜鸡蛋',
              updatedAt: '2026-12-28T00:00:00Z',
            },
            lastMealLog: null,
            relationFacts: [],
            shortagePreview: ['韭菜 300 g'],
            summary: '酱炒韭菜鸡蛋 · 缺 1 项',
            detail: '缺少 韭菜 300 g',
          }}
          status={{ label: '已记录', detail: '1 次', tone: 'neutral' }}
          usage={{ count: 1, last: '2026-12-28' }}
          getDefaultMealType={() => 'dinner'}
          getPrimaryFoodActionLabel={() => '记录这顿'}
          getRepurchaseLabel={() => '还没有选择'}
          getSecondaryFoodActionLabel={() => '编辑食物'}
          getSceneTags={() => ['家常小炒', '下饭菜']}
          onClose={onClose}
          onOpenPlanDialog={vi.fn()}
          onStartCook={vi.fn()}
          onEditRecipe={vi.fn()}
          onQuickAdd={vi.fn()}
          onEdit={vi.fn()}
          resolveAssetUrl={(url) => url}
          overlayRootClassName="food-workspace-overlay-root"
        />,
      );
    });

    const tabs = Array.from(view.querySelectorAll<HTMLButtonElement>('[role="tab"]'));
    expect(tabs.map((tab) => tab.textContent?.trim())).toEqual(['概览', '菜谱缺 1', '记录1']);
    expect(tabs[0]?.getAttribute('aria-selected')).toBe('true');

    // Click decision strip CTA -> jumps directly to 菜谱 tab
    const jumpBtn = view.querySelector<HTMLButtonElement>('.food-detail-decision-link');
    expect(jumpBtn?.textContent).toContain('看清单');
    act(() => jumpBtn?.click());
    expect(tabs[1]?.getAttribute('aria-selected')).toBe('true');

    // Readiness progress & photo-backed ingredient tiles ordered missing-first
    expect(view.querySelector('.food-detail-recipe-progress')?.textContent).toContain('已备齐 1 / 2');
    const ingRows = Array.from(view.querySelectorAll<HTMLElement>('.food-detail-ing-row'));
    expect(ingRows.map((row) => row.querySelector('.food-detail-ing-name')?.textContent)).toEqual(['韭菜', '食用油']);
    expect(ingRows[0]?.classList.contains('is-missing')).toBe(true);
    expect(ingRows[0]?.querySelector<HTMLImageElement>('.food-detail-ing-media img')?.getAttribute('src')).toBe('/media/chive-thumb.jpg');
    expect(ingRows[1]?.classList.contains('is-ready')).toBe(true);
    expect(ingRows[1]?.querySelector('.food-detail-ing-media .media-placeholder')).not.toBeNull();

    // Filter pills isolate missing / ready items cleanly
    const filterButtons = Array.from(view.querySelectorAll<HTMLButtonElement>('.food-detail-ing-filter-pill'));
    expect(filterButtons.map((btn) => btn.textContent?.trim())).toEqual(['全部 2', '缺料 1', '已备齐 1']);
    act(() => filterButtons[1]?.click());
    expect(view.querySelectorAll('.food-detail-ing-row')).toHaveLength(1);
    expect(view.querySelector('.food-detail-ing-name')?.textContent).toBe('韭菜');
    act(() => filterButtons[0]?.click());
    expect(view.querySelectorAll('.food-detail-ing-row')).toHaveLength(2);

    // Ready group collapse toggle hides ready tiles while keeping missing tiles visible
    const collapseBtn = view.querySelector<HTMLButtonElement>('.food-detail-ing-group-toggle');
    expect(collapseBtn?.textContent).toContain('收起');
    act(() => collapseBtn?.click());
    expect(view.querySelectorAll('.food-detail-ing-row')).toHaveLength(1);
    expect(collapseBtn?.textContent).toContain('展开');

    // Upgraded steps render title, estimated duration, and cooking tip
    const stepsEl = view.querySelector('.food-detail-recipe-steps-timeline');
    expect(stepsEl?.textContent).toContain('大火快炒');
    expect(stepsEl?.textContent).toContain('3 分钟');
    expect(stepsEl?.textContent).toContain('锅要烧热再下韭菜');

    // Click Records tab -> shows quick record and history panel
    act(() => tabs[2]?.click());
    expect(tabs[2]?.getAttribute('aria-selected')).toBe('true');
    const recordsPanel = view.querySelector<HTMLElement>('[id$="-panel-records"]');
    expect(recordsPanel?.hidden).toBe(false);

    // Click thumbnail -> opens photo lightbox portal and closes without dismissing drawer
    const thumbBtn = view.querySelector<HTMLButtonElement>('.food-detail-thumb-btn');
    expect(thumbBtn).not.toBeNull();
    act(() => thumbBtn?.click());
    const lightboxClose = document.body.querySelector<HTMLButtonElement>('.food-detail-lightbox-root .ui-overlay-close-btn');
    expect(lightboxClose).not.toBeNull();
    act(() => lightboxClose?.click());
    expect(document.body.querySelector('.food-detail-lightbox-root')).toBeNull();
    expect(onClose).not.toHaveBeenCalled();
  });
});
