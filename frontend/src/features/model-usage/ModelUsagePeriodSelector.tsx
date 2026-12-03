import { useMemo } from 'react';
import { DropdownSelect } from '../../components/ui-kit';
import { currentModelUsagePeriod } from './useModelUsageQueries';

function parsePeriod(period: string): { year: number; month: number } | null {
  const match = /^(\d{4})-(\d{2})$/.exec(period);
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  if (!Number.isInteger(year) || !Number.isInteger(month) || month < 1 || month > 12) {
    return null;
  }
  return { year, month };
}

function formatPeriodKey(year: number, month: number): string {
  return `${year}-${String(month).padStart(2, '0')}`;
}

export function formatModelUsagePeriodLabel(period: string): string {
  const parsed = parsePeriod(period);
  return parsed ? `${parsed.year} 年 ${parsed.month} 月` : period;
}

export function shiftModelUsagePeriod(period: string, deltaMonths: number): string | null {
  const parsed = parsePeriod(period);
  if (!parsed) return null;
  const total = parsed.year * 12 + (parsed.month - 1) + deltaMonths;
  if (total < 2000 * 12) return null;
  const year = Math.floor(total / 12);
  const month = (total % 12) + 1;
  return formatPeriodKey(year, month);
}

export function buildModelUsagePeriodOptions(selectedPeriod: string, maxPeriod: string, count = 24) {
  const options: Array<{ value: string; label: string }> = [];
  const seen = new Set<string>();
  const base = parsePeriod(maxPeriod) ? maxPeriod : selectedPeriod;
  for (let offset = 0; offset < count; offset += 1) {
    const candidate = shiftModelUsagePeriod(base, -offset);
    if (!candidate || seen.has(candidate)) continue;
    seen.add(candidate);
    options.push({ value: candidate, label: formatModelUsagePeriodLabel(candidate) });
  }
  if (selectedPeriod && parsePeriod(selectedPeriod) && !seen.has(selectedPeriod)) {
    options.push({ value: selectedPeriod, label: formatModelUsagePeriodLabel(selectedPeriod) });
    options.sort((left, right) => right.value.localeCompare(left.value));
  }
  return options;
}

export function ModelUsagePeriodSelector(props: {
  period: string;
  onChange: (period: string) => void;
}) {
  const maxPeriod = currentModelUsagePeriod();
  const options = useMemo(
    () => buildModelUsagePeriodOptions(props.period, maxPeriod),
    [props.period, maxPeriod],
  );
  const previousPeriod = shiftModelUsagePeriod(props.period, -1);
  const nextPeriod = shiftModelUsagePeriod(props.period, 1);
  const canGoNext = Boolean(nextPeriod && nextPeriod <= maxPeriod);

  return (
    <div className="model-usage-period-field">
      <span className="model-usage-period-label">统计周期</span>
      <div className="model-usage-period-control" role="group" aria-label="切换统计周期">
        <button
          type="button"
          className="model-usage-period-step"
          aria-label="上一月"
          disabled={!previousPeriod}
          onClick={() => {
            if (previousPeriod) props.onChange(previousPeriod);
          }}
        >
          <span aria-hidden="true">‹</span>
        </button>
        <DropdownSelect
          ariaLabel="选择统计周期"
          triggerAriaLabel="选择统计周期"
          className="model-usage-period-select"
          value={props.period}
          options={options}
          placeholder="选择月份"
          onChange={(next) => {
            if (/^\d{4}-\d{2}$/.test(next)) props.onChange(next);
          }}
        />
        <button
          type="button"
          className="model-usage-period-step"
          aria-label="下一月"
          disabled={!canGoNext}
          onClick={() => {
            if (canGoNext && nextPeriod) props.onChange(nextPeriod);
          }}
        >
          <span aria-hidden="true">›</span>
        </button>
      </div>
    </div>
  );
}
