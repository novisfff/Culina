// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type { ActivityLog } from '../../api/types';
import { FamilyActivityMobilePage, FamilyActivityModal } from './FamilyActivityViewer';
import type { FamilyActivityQueryState } from './FamilyActivityViewerModel';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
  vi.restoreAllMocks();
});

const auditLog: ActivityLog = {
  id: 'activity-1',
  family_id: 'family-1',
  actor_id: 'user-1',
  actor_name: '林然',
  action: 'update',
  entity_type: 'InventoryOperation',
  entity_id: 'op-1',
  summary: '完成了一次库存盘点：确认 5 项，调整 4 项',
  created_at: '2026-07-12T10:00:00.000Z',
};

const aiShoppingLog: ActivityLog = {
  id: 'activity-2',
  family_id: 'family-1',
  actor_id: 'user-1',
  actor_name: '林然',
  action: 'create',
  entity_type: 'ShoppingListItem',
  entity_id: 'shop-1',
  summary: 'AI 加入购物清单 蚝油',
  created_at: '2026-07-12T09:15:00.000Z',
};

function buildQueryState(overrides: Partial<FamilyActivityQueryState> = {}): FamilyActivityQueryState {
  return {
    data: undefined,
    isLoading: false,
    isError: false,
    isFetching: false,
    refetch: vi.fn(),
    ...overrides,
  };
}

async function flushQueries() {
  await act(async () => {
    await Promise.resolve();
    await new Promise<void>((resolve) => window.setTimeout(resolve, 0));
  });
  await act(async () => {
    await Promise.resolve();
    await new Promise<void>((resolve) => window.setTimeout(resolve, 0));
  });
}

function buttonByText(view: ParentNode, label: string) {
  const button = Array.from(view.querySelectorAll('button')).find(
    (candidate) => candidate.textContent?.trim() === label,
  );
  if (!button) throw new Error(`button not found: ${label}`);
  return button as HTMLButtonElement;
}

function renderActivityViewer(previewQuery: FamilyActivityQueryState, mode: 'modal' | 'mobile' = 'modal') {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  act(() => {
    root?.render(
      <QueryClientProvider client={client}>
        {mode === 'modal' ? (
          <FamilyActivityModal
            previewQuery={previewQuery}
            members={[]}
            onClose={vi.fn()}
          />
        ) : (
          <FamilyActivityMobilePage
            previewQuery={previewQuery}
            members={[]}
            onBack={vi.fn()}
          />
        )}
      </QueryClientProvider>
    );
  });
  return container;
}

describe('FamilyActivityViewer remote states and redesigned interactions', () => {
  it('shows loading rather than empty before the first viewer response', () => {
    vi.spyOn(api, 'getActivityLogs').mockImplementation(
      () => new Promise<ActivityLog[]>(() => undefined)
    );
    const view = renderActivityViewer(buildQueryState({ isLoading: true, isFetching: true }));
    expect(view.querySelector('[aria-label="家庭活动加载中"]')).not.toBeNull();
    expect(view.textContent).not.toContain('暂无家庭活动');
  });

  it('shows retry on a no-cache error', async () => {
    const request = vi.spyOn(api, 'getActivityLogs').mockRejectedValue(new Error('offline'));
    const view = renderActivityViewer(buildQueryState({ isError: true }));
    await flushQueries();
    act(() => buttonByText(view, '重试活动记录').click());
    await flushQueries();
    expect(request).toHaveBeenCalledTimes(2);
    expect(view.textContent).not.toContain('暂无家庭活动');
  });

  it('keeps cached rows on refresh failure', async () => {
    vi.spyOn(api, 'getActivityLogs').mockRejectedValue(new Error('offline'));
    const view = renderActivityViewer(buildQueryState({
      data: [auditLog], isError: true, isFetching: false,
    }));
    await flushQueries();
    expect(view.textContent).toContain(auditLog.summary);
    expect(buttonByText(view, '暂时无法更新，请重试')).not.toBeNull();
  });

  it('renders localized entity labels, AI inline pill, and conditional desktop reset button', async () => {
    vi.spyOn(api, 'getActivityLogs').mockResolvedValue([auditLog, aiShoppingLog]);
    const view = renderActivityViewer(buildQueryState({ data: [auditLog, aiShoppingLog] }));
    await flushQueries();

    expect(view.textContent).toContain('库存盘点');
    expect(view.textContent).not.toContain('InventoryOperation');
    expect(view.textContent).toContain('加入购物清单 蚝油');
    expect(view.querySelector('.family-activity-ai-pill')?.textContent).toContain('AI');
    expect(view.querySelector('.family-activity-reset-link')).toBeNull();

    act(() => buttonByText(view, '本周').click());
    await flushQueries();
    expect(view.querySelector('.family-activity-reset-link')).not.toBeNull();

    act(() => (view.querySelector('.family-activity-reset-link') as HTMLButtonElement).click());
    await flushQueries();
    expect(view.querySelector('.family-activity-reset-link')).toBeNull();
  });

  it('collapses secondary filters on mobile and shows removable active chips when selected', async () => {
    vi.spyOn(api, 'getActivityLogs').mockResolvedValue([auditLog, aiShoppingLog]);
    const view = renderActivityViewer(buildQueryState({ data: [auditLog, aiShoppingLog] }), 'mobile');
    await flushQueries();

    const trigger = view.querySelector('.family-activity-mobile-filter-trigger') as HTMLButtonElement;
    expect(trigger).not.toBeNull();
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
    expect(view.querySelector('#family-activity-mobile-filter-panel')).toBeNull();

    act(() => trigger.click());
    expect(trigger.getAttribute('aria-expanded')).toBe('true');
    expect(view.querySelector('#family-activity-mobile-filter-panel')).not.toBeNull();

    // Select a module filter inside the mobile filter drawer
    const moduleTrigger = view.querySelector('button[aria-label="模块：全部模块"]') as HTMLButtonElement;
    act(() => moduleTrigger.click());
    const shoppingOption = Array.from(document.body.querySelectorAll('[role="option"]')).find(
      (option) => option.textContent?.includes('采购清单')
    ) as HTMLButtonElement;
    expect(shoppingOption).toBeTruthy();
    act(() => shoppingOption.click());
    await flushQueries();

    // Collapse the drawer and confirm badge + active chip render
    act(() => buttonByText(view, '完成筛选').click());
    expect(view.querySelector('#family-activity-mobile-filter-panel')).toBeNull();
    expect(view.querySelector('.family-activity-mobile-filter-count')?.textContent?.trim()).toBe('1');
    expect(view.querySelector('.family-activity-active-chip')?.textContent).toContain('模块：采购清单');

    // Remove active chip directly
    const removeChipButton = view.querySelector('button[aria-label="移除模块：采购清单"]') as HTMLButtonElement;
    act(() => removeChipButton.click());
    await flushQueries();
    expect(view.querySelector('.family-activity-active-chip')).toBeNull();
  });
});
