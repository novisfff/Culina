// @vitest-environment jsdom

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { ModelUsageBreakdownItem } from '../../api/types';
import { ModelUsageTrend } from './ModelUsageTrend';

function dailyItem(date: string, cost: string): ModelUsageBreakdownItem {
  return {
    label: `${date} / llm`,
    capability: 'llm',
    provider: null,
    billing_model: null,
    meter: null,
    meter_total: null,
    local_day: date,
    request_count: 1,
    known_priced_cost_cny: cost,
    pricing_complete: true,
    unpriced_event_count: 0,
    total_cost_cny: cost,
  };
}

describe('ModelUsageTrend', () => {
  it('provides an accessible daily-cost chart and a text summary of the highest day', () => {
    const { container } = render(
      <ModelUsageTrend
        window={{ startDate: '2026-06-19', endDate: '2026-07-18', periods: ['2026-06', '2026-07'] }}
        items={[
          dailyItem('2026-07-17', '0.400000000000'),
          dailyItem('2026-07-18', '1.250000000000'),
          dailyItem('2026-07-18', '0.250000000000'),
        ]}
      />,
    );

    expect(screen.getByRole('img', { name: '最近 30 天每日模型费用趋势' }))
      .toHaveAccessibleDescription(/产生了费用/);
    expect(screen.getByText(/最高单日费用出现在 7 月 18 日/, { selector: 'p' })).toBeVisible();
    expect(screen.getByText(/¥1.50/, { selector: 'p' })).toBeVisible();
    expect(screen.queryByText('最高单日费用')).not.toBeInTheDocument();
    expect(screen.queryByText('有记录天数')).not.toBeInTheDocument();
    expect(container.querySelector('.model-usage-trend-line')).toBeInTheDocument();
    expect(container.querySelector('.model-usage-trend-area')).toBeInTheDocument();
    const axisLabels = Array.from(container.querySelectorAll('.model-usage-trend-axis-label')).map((node) => node.textContent);
    expect(axisLabels).toEqual(['¥1.50', '¥0.75', '¥0']);
  });

  it('keeps all 30 days plotted without a horizontal scroll track and supports count mode', () => {
    const { container, rerender } = render(
      <ModelUsageTrend
        window={{ startDate: '2026-07-25', endDate: '2026-08-23', periods: ['2026-07', '2026-08'] }}
        items={[dailyItem('2026-07-25', '1.000000000000')]}
      />,
    );
    expect(screen.queryByText('左右滑动查看全部 30 天')).not.toBeInTheDocument();
    expect(container.querySelectorAll('[data-trend-date]')).toHaveLength(30);
    expect(screen.getByText('7/25')).toBeVisible();
    expect(screen.getByText('8/23')).toBeVisible();

    rerender(
      <ModelUsageTrend
        metric="count"
        window={{ startDate: '2026-07-25', endDate: '2026-08-23', periods: ['2026-07', '2026-08'] }}
        items={[
          { ...dailyItem('2026-08-22', '0'), request_count: 14 },
          { ...dailyItem('2026-08-23', '0'), request_count: 42 },
        ]}
      />,
    );
    expect(screen.getByRole('img', { name: '最近 30 天每日模型调用趋势' })).toHaveAccessibleDescription(/峰值出现在 8 月 23 日/);
    expect(screen.getByText('42 次')).toBeVisible();
  });

  it('offers a direct switch button to count trend when cost is zero but requests exist', () => {
    const onSwitchMetric = vi.fn();
    render(
      <ModelUsageTrend
        metric="cost"
        window={{ startDate: '2026-07-25', endDate: '2026-08-23', periods: ['2026-07', '2026-08'] }}
        items={[{ ...dailyItem('2026-08-23', '0'), request_count: 12 }]}
        onSwitchMetric={onSwitchMetric}
      />,
    );
    expect(screen.getByText('这 30 天已计入费用为 ¥0.00')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '切换查看调用次数趋势' }));
    expect(onSwitchMetric).toHaveBeenCalledWith('count');
  });

  it.each([
    { items: [], message: '这 30 天还没有已计入费用的记录' },
    { items: [dailyItem('2026-08-23', '0')], message: '这 30 天已计入费用为 ¥0.00' },
  ])('distinguishes zero-priced records from no records: $message', ({ items, message }) => {
    render(<ModelUsageTrend window={{ startDate: '2026-07-25', endDate: '2026-08-23', periods: ['2026-07', '2026-08'] }} items={items} />);
    expect(screen.getByText(message)).toBeVisible();
    expect(screen.queryByText(/1 天产生了费用/)).not.toBeInTheDocument();
  });

  it('does not round a positive sub-cent peak down to a zero-cost label', () => {
    render(<ModelUsageTrend window={{ startDate: '2026-08-01', endDate: '2026-08-30', periods: ['2026-08'] }} items={[dailyItem('2026-08-23', '0.00001')]} />);
    expect(screen.getByRole('img', { name: '最近 30 天每日模型费用趋势' })).toHaveAccessibleDescription(/小于 ¥0.01/);
  });

  it('updates the interactive single-day readout via accessible buttons and point clicks without nested SVG roles', () => {
    const { container, rerender } = render(
      <ModelUsageTrend
        window={{ startDate: '2026-06-19', endDate: '2026-07-18', periods: ['2026-06', '2026-07'] }}
        items={[
          dailyItem('2026-07-17', '0.400000000000'),
          dailyItem('2026-07-18', '1.500000000000'),
        ]}
      />,
    );

    const svg = screen.getByRole('img', { name: '最近 30 天每日模型费用趋势' });
    expect(svg.querySelector('[role="button"], [tabindex]')).toBeNull();
    expect(screen.getByText('单日查看 · 7 月 18 日')).toBeVisible();

    const prevButton = screen.getByRole('button', { name: '查看前一天' });
    const nextButton = screen.getByRole('button', { name: '查看后一天' });
    expect(nextButton).toBeDisabled();

    fireEvent.click(prevButton);
    expect(screen.getByText('单日查看 · 7 月 17 日')).toBeVisible();
    expect(nextButton).not.toBeDisabled();

    const day18Group = container.querySelector('[data-trend-date="2026-07-18"]')!;
    fireEvent.click(day18Group);
    expect(screen.getByText('单日查看 · 7 月 18 日')).toBeVisible();

    rerender(
      <ModelUsageTrend
        window={{ startDate: '2026-07-01', endDate: '2026-07-30', periods: ['2026-07'] }}
        items={[dailyItem('2026-07-20', '2.100000000000')]}
      />,
    );
    expect(screen.getByText('单日查看 · 7 月 20 日')).toBeVisible();

    rerender(
      <ModelUsageTrend
        window={{ startDate: '2026-07-01', endDate: '2026-07-30', periods: ['2026-07'] }}
        items={[]}
      />,
    );
    expect(screen.queryByText(/单日查看/)).not.toBeInTheDocument();
  });
});
