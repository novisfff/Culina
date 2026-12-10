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
    const factItems = Array.from(view.querySelectorAll<HTMLElement>('.food-fact-item'));
    const expiryFact = factItems.find((item) => item.textContent?.includes('到期日期'));
    expect(expiryFact?.querySelector('.food-fact-icon-wrapper.tone-danger')).not.toBeNull();
    const emptyFact = factItems.find((item) => item.textContent?.includes('备注'));
    expect(emptyFact?.querySelector('.food-fact-icon-wrapper.tone-warning')).not.toBeNull();
    // Ready-made detail section should not duplicate 库存/品牌 already in 关键信息
    const stockFactCount = factItems.filter((item) => item.querySelector('.food-fact-label')?.textContent === '库存').length;
    expect(stockFactCount).toBe(1);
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

  it('keeps the sticky header compact and renders long escaped notes in a collapsible body card', () => {
    const longFood: Food = {
      ...buildFood(),
      id: 'food-tofu',
      name: '家常豆腐',
      routine_note: '',
      scene_tags: ['家常下饭'],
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
          getRepurchaseLabel={() => '适合复吃'}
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

    const headerSubtle = view.querySelector<HTMLElement>('.workspace-overlay-titleblock .subtle');
    expect(headerSubtle?.textContent).toBe('家常下饭 · 适合晚餐');
    expect(headerSubtle?.textContent).not.toContain('煎豆腐不粘不碎秘诀');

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
});
