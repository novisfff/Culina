// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { PropsWithChildren } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type {
  ModelUsageBreakdown,
  ModelUsageFamilyBreakdown,
  ModelUsageFamilyBreakdownItem,
  ModelUsageFamilyOverview,
  ModelUsagePersonalBreakdown,
  ModelUsagePersonalBreakdownItem,
  ModelUsagePersonalOverview,
} from '../../api/types';
import { queryKeys } from '../../api/queryKeys';
import { ModelUsageWorkspace } from './ModelUsageWorkspace';

const modelUsageApi = vi.hoisted(() => ({
  getMyModelUsageOverview: vi.fn(),
  getMyModelUsageBreakdown: vi.fn(),
  getFamilyModelUsageOverview: vi.fn(),
  getFamilyModelUsageBreakdown: vi.fn(),
}));

vi.mock('../../api/client', () => ({ api: modelUsageApi }));

function personalOverview(overrides: Partial<ModelUsagePersonalOverview> = {}): ModelUsagePersonalOverview {
  return {
    family_id: 'family-1',
    scope: 'me',
    period: '2026-07',
    source: 'raw',
    usage_mode: 'simple',
    request_count: 3,
    known_priced_cost_cny: '1.500000000000',
    pricing_complete: true,
    unpriced_event_count: 0,
    total_cost_cny: '1.500000000000',
    meter_totals: [{ meter: 'input_tokens', quantity: '120.000000000000' }],
    ...overrides,
  };
}

function familyOverview(overrides: Partial<ModelUsageFamilyOverview> = {}): ModelUsageFamilyOverview {
  return {
    ...personalOverview(),
    scope: 'family',
    request_count: 5,
    ...overrides,
  };
}

function breakdown(scope: 'me'): ModelUsagePersonalBreakdown;
function breakdown(scope: 'family'): ModelUsageFamilyBreakdown;
function breakdown(scope: 'me' | 'family'): ModelUsageBreakdown {
  const item = {
    label: 'llm',
    capability: 'llm' as const,
    meter: null,
    meter_total: null,
    local_day: null,
    request_count: 3,
    known_priced_cost_cny: '1.500000000000',
    pricing_complete: true,
    unpriced_event_count: 0,
    total_cost_cny: '1.500000000000',
  } satisfies ModelUsagePersonalBreakdownItem;
  if (scope === 'me') {
    return {
      family_id: 'family-1',
      scope,
      period: '2026-07',
      source: 'raw',
      usage_mode: 'simple',
      group_by: 'capability',
      items: [item],
    };
  }
  return {
    family_id: 'family-1',
    scope,
    period: '2026-07',
    source: 'raw',
    usage_mode: 'simple',
    group_by: 'capability',
    items: [{
      ...item,
      provider: null,
      billing_model: null,
    } satisfies ModelUsageFamilyBreakdownItem],
  };
}

function dailyBreakdown(scope: 'me'): ModelUsagePersonalBreakdown;
function dailyBreakdown(scope: 'family'): ModelUsageFamilyBreakdown;
function dailyBreakdown(scope: 'me' | 'family'): ModelUsageBreakdown {
  const item = {
    label: '2026-07-18 / llm',
    capability: 'llm' as const,
    meter: null,
    meter_total: null,
    local_day: '2026-07-18',
    request_count: 3,
    known_priced_cost_cny: '1.500000000000',
    pricing_complete: true,
    unpriced_event_count: 0,
    total_cost_cny: '1.500000000000',
  } satisfies ModelUsagePersonalBreakdownItem;
  if (scope === 'me') {
    return {
      family_id: 'family-1',
      scope,
      period: '2026-07',
      source: 'raw',
      usage_mode: 'simple',
      group_by: 'daily_capability_cost',
      items: [item],
    };
  }
  return {
    family_id: 'family-1',
    scope,
    period: '2026-07',
    source: 'raw',
    usage_mode: 'simple',
    group_by: 'daily_capability_cost',
    items: [{
      ...item,
      provider: null,
      billing_model: null,
    } satisfies ModelUsageFamilyBreakdownItem],
  };
}

function createQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
}

function renderWorkspace(props: Partial<React.ComponentProps<typeof ModelUsageWorkspace>> = {}) {
  const queryClient = createQueryClient();
  function Wrapper(wrapperProps: PropsWithChildren) {
    return <QueryClientProvider client={queryClient}>{wrapperProps.children}</QueryClientProvider>;
  }
  return {
    queryClient,
    ...render(
      <ModelUsageWorkspace
        familyId="family-1"
        role="Owner"
        isPhoneViewport={false}
        onBack={vi.fn()}
        {...props}
      />,
      { wrapper: Wrapper },
    ),
  };
}

function resolveOwner() {
  modelUsageApi.getFamilyModelUsageOverview.mockResolvedValue(familyOverview());
  modelUsageApi.getFamilyModelUsageBreakdown.mockResolvedValue(breakdown('family'));
  modelUsageApi.getMyModelUsageOverview.mockResolvedValue(personalOverview());
  modelUsageApi.getMyModelUsageBreakdown.mockResolvedValue(breakdown('me'));
}

describe('ModelUsageWorkspace', () => {
  beforeEach(() => {
    Object.values(modelUsageApi).forEach((mock) => mock.mockReset());
  });

  it('lets owners switch between family and personal usage with the 4-card KPI strip', async () => {
    resolveOwner();
    const user = userEvent.setup();
    renderWorkspace();

    expect(await screen.findByRole('heading', { name: '家庭模型用量' })).toBeVisible();
    const summary = screen.getByRole('region', { name: '7 月用量概览' });
    expect(within(summary).getByText('7 月费用')).toBeVisible();
    expect(within(summary).getByText('¥1.50')).toBeVisible();
    expect(within(summary).getByText('调用总次数')).toBeVisible();
    expect(within(summary).getByText('5')).toBeVisible();
    expect(screen.queryByRole('button', { name: '预算设置' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: '我的' }));

    expect(await screen.findByRole('heading', { name: '我的模型用量' })).toBeVisible();
    const personalSummary = screen.getByRole('region', { name: '7 月用量概览' });
    expect(within(personalSummary).getByText('3')).toBeVisible();
    expect(screen.queryByRole('tab', { name: '按模型' })).not.toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: '按成员' })).not.toBeInTheDocument();
  });

  it('opens request records with the currently selected month and personal scope', async () => {
    resolveOwner();
    const user = userEvent.setup();
    const onOpenRequestLogs = vi.fn();
    renderWorkspace({ onOpenRequestLogs });
    await screen.findByRole('heading', { name: '家庭模型用量' });
    await user.click(screen.getByRole('button', { name: '我的' }));
    await user.click(screen.getByRole('button', { name: '选择统计周期' }));
    await user.click(screen.getByRole('option', { name: '2026 年 6 月' }));
    await user.click(await screen.findByRole('button', { name: '请求记录' }));
    expect(onOpenRequestLogs).toHaveBeenCalledWith({ period: '2026-06', scope: 'me' });
  });

  it('loads the daily trend alongside the default capability breakdown', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date('2026-07-30T03:00:00.000Z'));
    try {
      resolveOwner();
      modelUsageApi.getFamilyModelUsageBreakdown.mockImplementation((_period: string, groupBy: string) =>
        Promise.resolve(groupBy === 'daily_capability_cost' ? dailyBreakdown('family') : breakdown('family')),
      );
      renderWorkspace();

      expect(await screen.findByRole('img', { name: '最近 30 天每日模型费用趋势' })).toBeVisible();
      expect(modelUsageApi.getFamilyModelUsageBreakdown).toHaveBeenCalledWith('2026-07', 'capability');
      expect(modelUsageApi.getFamilyModelUsageBreakdown).toHaveBeenCalledWith('2026-07', 'daily_capability_cost');
    } finally {
      vi.useRealTimers();
    }
  });

  it('labels the trend panel separately from the horizontal tabs that control the breakdown list', async () => {
    resolveOwner();
    modelUsageApi.getFamilyModelUsageBreakdown.mockImplementation((_period: string, groupBy: string) =>
      Promise.resolve(groupBy === 'daily_capability_cost' ? dailyBreakdown('family') : breakdown('family')),
    );
    renderWorkspace();

    expect(await screen.findByRole('heading', { name: '每日费用趋势' })).toBeVisible();
    expect(screen.getByText('近 30 天')).toBeVisible();
    expect(screen.getByRole('heading', { name: '使用明细' })).toBeVisible();
    expect(screen.getByRole('tablist', { name: '查看方式' })).toBeVisible();
    expect(screen.getByRole('tab', { name: '按功能' })).toHaveAttribute('aria-selected', 'true');
  });

  it('orders summary before charts and the breakdown ledger', async () => {
    resolveOwner();
    renderWorkspace();

    const summary = (await screen.findByRole('region', { name: '7 月用量概览' }));
    const insights = screen.getByRole('heading', { name: '趋势与构成' }).closest('section');
    const details = screen.getByRole('heading', { name: '使用明细' }).closest('section');

    const sections = [summary, insights, details];
    expect(sections.every(Boolean)).toBe(true);
    sections.slice(1).forEach((section, index) => {
      const previous = sections[index];
      if (!previous || !section) throw new Error('Expected all model usage sections to render');
      expect(previous.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });
  });

  it('presents the usage breakdown as a scannable ledger section with request counts', async () => {
    resolveOwner();
    renderWorkspace();

    const heading = await screen.findByRole('heading', { name: '使用明细' });
    const section = heading.closest('section');

    expect(section).toHaveClass('model-usage-breakdown-ledger');
    const table = within(section as HTMLElement).getByRole('table', { name: '使用明细' });
    expect(table).toHaveClass('model-usage-breakdown-table');
    expect(within(table).getByRole('columnheader', { name: '功能' })).toBeVisible();
    expect(within(table).getByRole('columnheader', { name: '请求次数' })).toBeVisible();
    expect(within(table).getByRole('columnheader', { name: '已计入费用' })).toBeVisible();
    expect(within(table).getByRole('columnheader', { name: '定价状态' })).toBeVisible();
  });

  it('auto-switches charts to request count mode when recorded cost is zero and lets users toggle back', async () => {
    resolveOwner();
    modelUsageApi.getFamilyModelUsageOverview.mockResolvedValue(familyOverview({
      request_count: 1727,
      known_priced_cost_cny: '0.000000000000',
      total_cost_cny: '0.000000000000',
    }));
    modelUsageApi.getFamilyModelUsageBreakdown.mockImplementation((_period: string, groupBy: string) =>
      Promise.resolve(
        groupBy === 'daily_capability_cost'
          ? {
              ...dailyBreakdown('family'),
              items: [{ ...dailyBreakdown('family').items[0], request_count: 116, known_priced_cost_cny: '0.000000000000' }],
            }
          : {
              ...breakdown('family'),
              items: [{ ...breakdown('family').items[0], request_count: 1727, known_priced_cost_cny: '0.000000000000' }],
            },
      ),
    );
    const user = userEvent.setup();
    renderWorkspace({ initialPeriod: '2026-07' });

    expect(await screen.findByRole('heading', { name: '每日调用趋势' })).toBeVisible();
    expect(screen.getByRole('heading', { name: '功能调用分布' })).toBeVisible();
    expect(screen.getByRole('button', { name: '按次数' })).toHaveAttribute('aria-pressed', 'true');

    await user.click(screen.getByRole('button', { name: '按费用' }));
    expect(await screen.findByRole('heading', { name: '每日费用趋势' })).toBeVisible();
    expect(screen.getByRole('button', { name: '切换查看调用次数趋势' })).toBeVisible();
    expect(screen.getByRole('button', { name: '查看调用次数占比' })).toBeVisible();
  });

  it('requests overview, selected breakdown and daily trend for the selected historical month', async () => {
    resolveOwner();
    const user = userEvent.setup();
    renderWorkspace();

    await screen.findByRole('heading', { name: '家庭模型用量' });
    await user.click(screen.getByRole('button', { name: '选择统计周期' }));
    await user.click(screen.getByRole('option', { name: '2026 年 6 月' }));

    await waitFor(() => expect(modelUsageApi.getFamilyModelUsageOverview).toHaveBeenCalledWith('2026-06'));
    expect(modelUsageApi.getFamilyModelUsageBreakdown).toHaveBeenCalledWith('2026-06', 'capability');
    expect(modelUsageApi.getFamilyModelUsageBreakdown).toHaveBeenCalledWith('2026-06', 'daily_capability_cost');
  });

  it('keeps unambiguous meter totals visible in the phone KPI strip and meter tab', async () => {
    resolveOwner();
    modelUsageApi.getFamilyModelUsageOverview.mockResolvedValue(familyOverview({
      known_priced_cost_cny: '0.000000000000',
      total_cost_cny: '0.000000000000',
      meter_totals: [{ meter: 'generated_images', quantity: '2.000000000000' }],
    }));
    modelUsageApi.getFamilyModelUsageBreakdown.mockResolvedValue({
      ...breakdown('family'),
      items: [],
    });
    const user = userEvent.setup();
    renderWorkspace({ isPhoneViewport: true });

    const summary = await screen.findByRole('region', { name: '7 月用量概览' });
    expect(within(summary).getByText('多媒体与搜索')).toBeVisible();
    expect(within(summary).getByText('2')).toBeVisible();
    expect(screen.getByRole('button', { name: '返回家庭页' })).toBeVisible();

    await user.click(screen.getByRole('tab', { name: '按计量单位' }));
    expect(await screen.findByText('生成图片')).toBeVisible();
  });

  it('shows concise unpriced counts right inside the summary section and notice banner', async () => {
    resolveOwner();
    modelUsageApi.getFamilyModelUsageOverview.mockResolvedValue(familyOverview({
      known_priced_cost_cny: '12.345000000000',
      pricing_complete: false,
      unpriced_event_count: 1,
    }));
    renderWorkspace();

    const summary = await screen.findByRole('region', { name: '7 月用量概览' });
    expect(within(summary).getByText('¥12.35')).toBeVisible();
    expect(within(summary).getByText('另有 1 次请求尚未定价')).toBeVisible();
  });

  it('shows provider, model and request count in model breakdowns via tabs', async () => {
    resolveOwner();
    modelUsageApi.getFamilyModelUsageBreakdown.mockImplementation((period: string, groupBy: string) => {
      if (groupBy === 'provider_model') {
        return Promise.resolve({
          ...breakdown('family'),
          period,
          group_by: 'provider_model' as const,
          items: [{
            ...breakdown('family').items[0],
            label: 'OpenAI / gpt-4.1-mini',
            capability: null,
            provider: 'OpenAI',
            billing_model: 'gpt-4.1-mini',
            request_count: 7,
          }],
        });
      }
      return Promise.resolve(groupBy === 'daily_capability_cost' ? dailyBreakdown('family') : breakdown('family'));
    });
    renderWorkspace();

    await screen.findByRole('heading', { name: '家庭模型用量' });
    const user = userEvent.setup();
    await user.click(screen.getByRole('tab', { name: '按模型' }));

    const table = await screen.findByRole('table', { name: '使用明细' });
    expect(within(table).getByRole('columnheader', { name: '模型服务' })).toBeVisible();
    expect(within(table).getByRole('columnheader', { name: '请求次数' })).toBeVisible();
    expect(within(table).getByText('gpt-4.1-mini')).toBeVisible();
    expect(within(table).getByText('OpenAI')).toBeVisible();
    expect(within(table).getByText('7 次')).toBeVisible();
  });

  it('keeps ordinary members on personal usage and never renders family scope controls or budget settings', async () => {
    modelUsageApi.getMyModelUsageOverview.mockResolvedValue(personalOverview());
    modelUsageApi.getMyModelUsageBreakdown.mockResolvedValue(breakdown('me'));
    renderWorkspace({ role: 'Member' });

    expect(await screen.findByRole('heading', { name: '我的模型用量' })).toBeVisible();
    expect(screen.queryByRole('button', { name: '家庭' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '预算设置' })).not.toBeInTheDocument();
    await waitFor(() => expect(modelUsageApi.getFamilyModelUsageOverview).not.toHaveBeenCalled());
  });

  it('labels cached data when an offline refresh fails', async () => {
    resolveOwner();
    const originalOnline = navigator.onLine;
    Object.defineProperty(navigator, 'onLine', { configurable: true, value: false });
    try {
      const { queryClient } = renderWorkspace({ initialPeriod: '2026-07' });
      expect(await screen.findByRole('heading', { name: '家庭模型用量' })).toBeVisible();

      modelUsageApi.getFamilyModelUsageOverview.mockRejectedValueOnce(new Error('offline'));
      await act(async () => {
        await queryClient.invalidateQueries({
          queryKey: queryKeys.modelUsageOverview('family-1', 'family', '2026-07'),
        });
      });

      expect(await screen.findByText('当前离线，以下显示已缓存的数据。')).toBeVisible();
      expect(screen.getByRole('heading', { name: '家庭模型用量' })).toBeVisible();
    } finally {
      Object.defineProperty(navigator, 'onLine', { configurable: true, value: originalOnline });
    }
  });

  it('keeps an empty usage month distinct from a failed load', async () => {
    resolveOwner();
    modelUsageApi.getFamilyModelUsageOverview.mockResolvedValue(familyOverview({
      request_count: 0,
      known_priced_cost_cny: '0.000000000000',
      total_cost_cny: '0.000000000000',
      meter_totals: [],
    }));
    modelUsageApi.getFamilyModelUsageBreakdown.mockResolvedValue({ ...breakdown('family'), items: [] });
    renderWorkspace();

    expect(await screen.findByRole('heading', { name: '当前统计周期还没有模型使用记录' })).toBeVisible();
    expect(screen.getByText('使用菜谱生成、图片识别等功能后，费用和用量会自动记录在这里。')).toBeVisible();
    expect(screen.queryByText('模型用量加载失败')).not.toBeInTheDocument();
  });

  it('shows a disabled state without querying when usageMode is off', async () => {
    const onBack = vi.fn();
    const user = userEvent.setup();
    renderWorkspace({ usageMode: 'off', onBack });

    expect(screen.getByText('已关闭模型用量记录')).toBeVisible();
    expect(modelUsageApi.getFamilyModelUsageOverview).not.toHaveBeenCalled();
    expect(modelUsageApi.getMyModelUsageOverview).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: '返回家庭' }));
    expect(onBack).toHaveBeenCalledTimes(1);
  });

  it('shows a recoverable full error when no overview data can be loaded', async () => {
    modelUsageApi.getFamilyModelUsageOverview.mockRejectedValue(new Error('service unavailable'));
    modelUsageApi.getFamilyModelUsageBreakdown.mockResolvedValue(breakdown('family'));
    renderWorkspace();

    expect(await screen.findByText('模型用量加载失败')).toBeVisible();
    expect(screen.getByRole('button', { name: '重新加载' })).toBeVisible();
  });

  it('returns to family from the no-context state without starting usage requests', async () => {
    const onBack = vi.fn();
    const user = userEvent.setup();
    renderWorkspace({ familyId: '', onBack });

    expect(screen.getByText('暂时没有家庭上下文')).toBeVisible();
    await user.click(screen.getByRole('button', { name: '返回家庭' }));

    expect(onBack).toHaveBeenCalledTimes(1);
    expect(modelUsageApi.getFamilyModelUsageOverview).not.toHaveBeenCalled();
    expect(modelUsageApi.getMyModelUsageOverview).not.toHaveBeenCalled();
  });

  it('steps months with prev/next buttons and jumps Owners to price settings when unpriced', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date('2026-07-18T08:00:00.000Z'));
    try {
      resolveOwner();
      modelUsageApi.getFamilyModelUsageOverview.mockResolvedValue(familyOverview({
        pricing_complete: false,
        unpriced_event_count: 2,
      }));
      const onOpenPriceSettings = vi.fn();
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      renderWorkspace({ onOpenPriceSettings });

      await screen.findByRole('heading', { name: '家庭模型用量' });
      expect(screen.getByRole('button', { name: '下一月' })).toBeDisabled();

      await user.click(screen.getByRole('button', { name: '上一月' }));
      await waitFor(() => expect(modelUsageApi.getFamilyModelUsageOverview).toHaveBeenCalledWith('2026-06'));
      expect(await screen.findByRole('button', { name: '下一月' })).toBeEnabled();

      await user.click(screen.getByRole('button', { name: '前往配置价格' }));
      expect(onOpenPriceSettings).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('reacts to browser offline and online events in real time', async () => {
    const originalOnline = navigator.onLine;
    Object.defineProperty(navigator, 'onLine', { configurable: true, value: true });
    try {
      resolveOwner();
      renderWorkspace();
      await screen.findByRole('heading', { name: '家庭模型用量' });
      expect(screen.queryByText('当前离线，以下显示已缓存的数据。')).not.toBeInTheDocument();

      Object.defineProperty(navigator, 'onLine', { configurable: true, value: false });
      await act(async () => {
        window.dispatchEvent(new Event('offline'));
      });
      expect(await screen.findByText('当前离线，以下显示已缓存的数据。')).toBeVisible();

      Object.defineProperty(navigator, 'onLine', { configurable: true, value: true });
      await act(async () => {
        window.dispatchEvent(new Event('online'));
      });
      await waitFor(() => expect(screen.queryByText('当前离线，以下显示已缓存的数据。')).not.toBeInTheDocument());
    } finally {
      Object.defineProperty(navigator, 'onLine', { configurable: true, value: originalOnline });
    }
  });
});
