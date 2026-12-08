import { useMemo, useState } from 'react';
import type { AiQualityMetrics } from '../../../api/types';
import { StateBlock, StatusBadge } from '../../../components/ui-kit';
import {
  AI_INTENT_LABELS,
  AI_DIAGNOSTIC_LABELS,
  AI_CLARIFICATION_LABELS,
  AI_SKILL_LABELS,
  AI_TRACE_ERROR_LABELS,
  AI_TOKEN_USAGE_WINDOWS,
  type AiTokenUsageWindowKey,
  aiRunSuccessRate,
  formatAiDuration,
  formatAiRate,
  formatAiMetricLabel,
  formatAiTokenCost,
  formatAiTokenCount,
  sumAiNestedStatus,
  topAiMetricEntry,
} from './AiQualityMetricsModel';

type AiQualityDiagnosticsCardProps = {
  metrics?: AiQualityMetrics | null;
  isLoading: boolean;
  isError: boolean;
  aiStatusLabel?: string;
  isAiUnavailable?: boolean;
  supportsVision?: boolean;
  supportsVoice?: boolean;
  onOpenMemories?: () => void;
  onRetry: () => void;
};

type MetricTone = 'success' | 'warning' | 'danger' | 'neutral';

function StatCard({
  label,
  value,
  hint,
}: {
  label: string;
  value: string;
  hint: string;
}) {
  return (
    <article className="ai-quality-stat">
      <span className="ai-quality-stat-label">{label}</span>
      <strong className="ai-quality-stat-value">{value}</strong>
      <small className="ai-quality-stat-hint">{hint}</small>
    </article>
  );
}

function SignalItem({
  label,
  value,
  tone = 'neutral',
}: {
  label: string;
  value: string;
  tone?: MetricTone;
}) {
  return (
    <div className={`ai-quality-signal is-${tone}`}>
      <span className="ai-quality-signal-label">{label}</span>
      <strong className="ai-quality-signal-value">{value}</strong>
    </div>
  );
}

function MiniMetric({ label, value }: { label: string; value: string }) {
  return (
    <div className="ai-quality-mini">
      <span className="ai-quality-mini-label">{label}</span>
      <strong className="ai-quality-mini-value">{value}</strong>
    </div>
  );
}

export function AiQualityDiagnosticsCard({
  metrics,
  isLoading,
  isError,
  aiStatusLabel,
  isAiUnavailable = false,
  supportsVision,
  supportsVoice,
  onOpenMemories,
  onRetry,
}: AiQualityDiagnosticsCardProps) {
  const [tokenWindow, setTokenWindow] = useState<AiTokenUsageWindowKey>('24h');
  const topSkill = topAiMetricEntry(metrics?.routing_skill_counts);
  const topIntent = topAiMetricEntry(metrics?.intent_counts);
  const topClarification = topAiMetricEntry(metrics?.clarification_reasons);
  const topDiagnostic = topAiMetricEntry(metrics?.skill_diagnostics);
  const topTraceError = topAiMetricEntry(metrics?.trace_metrics.errorCodes);
  const failedRuns = metrics?.status_counts.failed ?? 0;
  const failedTraceItems = (metrics?.trace_metrics.failedSpanCount ?? 0) + (metrics?.trace_metrics.failedExchangeCount ?? 0);
  const pendingApprovals = sumAiNestedStatus(metrics?.approval_by_draft_type, 'pending');
  const hasRunWarning = failedRuns > 0 || failedTraceItems > 0;
  const selectedTokenUsage = useMemo(() => {
    const windows = metrics?.token_usage?.windows ?? {};
    return (
      windows[tokenWindow] ?? {
        hours: tokenWindow === '24h' ? 24 : tokenWindow === '7d' ? 168 : 720,
        exchangeCount: 0,
        inputTokens: 0,
        outputTokens: 0,
        totalTokens: 0,
        cachedTokens: 0,
        estimatedCostUsd: 0,
      }
    );
  }, [metrics?.token_usage?.windows, tokenWindow]);

  if (isLoading && !metrics) {
    return (
      <section className="ai-quality-card" aria-label="AI 使用情况">
        <div className="ai-quality-card-head">
          <div>
            <span className="ai-quality-eyebrow">处理概览</span>
            <strong>正在读取最近的 AI 处理记录</strong>
          </div>
        </div>
        <p className="ai-quality-note">稍等一下，我在整理最近的 AI 处理情况。</p>
      </section>
    );
  }

  if (isError) {
    return (
      <section className="ai-quality-card is-error" aria-label="AI 使用情况">
        <StateBlock
          status="error"
          title="暂时读不到指标"
          description="读取最近的 AI 处理情况失败，请稍后重试。"
          actionLabel="重新读取"
          onAction={onRetry}
        />
      </section>
    );
  }

  if (!metrics || metrics.run_count === 0) {
    return (
      <section className="ai-quality-card" aria-label="AI 使用情况">
        <div className="ai-quality-card-head">
          <div>
            <span className="ai-quality-eyebrow">处理概览</span>
            <strong>还没有 AI 处理记录</strong>
          </div>
        </div>
        <p className="ai-quality-note">使用一次 AI 助手后，这里会显示处理结果、用量和限制情况。</p>
      </section>
    );
  }

  const runAlertValue = hasRunWarning
    ? `失败 ${failedRuns} 次 · 发现 ${failedTraceItems} 个异常`
    : '运行正常';
  const watchValue = topTraceError
      ? `${formatAiMetricLabel(topTraceError.key, AI_TRACE_ERROR_LABELS)} · ${topTraceError.count}`
    : topClarification
      ? `${formatAiMetricLabel(topClarification.key, AI_CLARIFICATION_LABELS)} · ${topClarification.count}`
      : topDiagnostic
        ? `${formatAiMetricLabel(topDiagnostic.key, AI_DIAGNOSTIC_LABELS)} · ${topDiagnostic.count}`
        : pendingApprovals
          ? `待确认 · ${pendingApprovals}`
          : '运行正常';
  const hasWatchItem = Boolean(topTraceError || topClarification || topDiagnostic || pendingApprovals);
  const providerValue = metrics.trace_metrics.llmExchangeCount
    ? `${formatAiDuration(metrics.trace_metrics.averageProviderDurationMs)} · ${metrics.trace_metrics.averageProviderRounds} 个阶段`
    : '还没有数据';
  const toolValue = metrics.trace_metrics.traceSpanCount
    ? formatAiDuration(metrics.trace_metrics.averageToolDurationMs)
    : '还没有数据';
  const scriptValue = metrics.trace_metrics.traceSpanCount
    ? formatAiDuration(metrics.trace_metrics.averageScriptDurationMs)
    : '还没有数据';
  const tokenCost = formatAiTokenCost(selectedTokenUsage.estimatedCostUsd);
  const tokenHint =
    selectedTokenUsage.exchangeCount > 0
    ? `${selectedTokenUsage.exchangeCount} 次请求${tokenCost === '—' ? '' : ` · 约 ${tokenCost}`}`
      : '还没有数据';

  const topIntentLabel = topIntent ? formatAiMetricLabel(topIntent.key, AI_INTENT_LABELS) : '日常厨房问答';
  const completedRuns = metrics.status_counts.completed ?? 0;

  return (
    <section className="ai-quality-card" aria-label="AI 使用情况">
      <div className={`ai-quality-family-banner${isAiUnavailable ? ' is-unavailable' : hasRunWarning ? ' is-attention' : ''}`}>
        <div className="ai-quality-family-banner-main">
          <span className={`ai-quality-status-dot${isAiUnavailable ? ' is-unavailable' : hasRunWarning ? ' is-attention' : ''}`} aria-hidden="true" />
          <div>
            <strong>{aiStatusLabel || (isAiUnavailable ? 'AI 服务暂不可用' : 'AI 服务已就绪')}</strong>
            <span>最近 {metrics.run_count} 次处理 · {hasRunWarning ? '有待留意项，可展开下方诊断查看' : '整体运行稳定'}</span>
          </div>
        </div>
        <div className="ai-quality-family-badges">
          {supportsVision ? <span className="ai-quality-cap-pill">识图</span> : null}
          {supportsVoice ? <span className="ai-quality-cap-pill">语音</span> : null}
          <StatusBadge
            tone={hasRunWarning ? 'warning' : 'success'}
            className={`ai-quality-health ${hasRunWarning ? 'is-attention' : 'is-stable'}`}
          >
            {hasRunWarning ? '有待处理提醒' : '处理正常'}
          </StatusBadge>
        </div>
      </div>

      <div className="ai-quality-family-kpis" aria-label="近期家庭助手概况">
        <article className="ai-quality-family-kpi">
          <span>近期协助</span>
          <strong>{completedRuns} / {metrics.run_count} 次</strong>
          <small>最常帮家里：{topIntentLabel}</small>
        </article>
        <article className="ai-quality-family-kpi">
          <span>方案采用</span>
          <strong>{formatAiRate(metrics.operational_metrics.draftFirstPassRate)}</strong>
          <small>草稿一次确认通过</small>
        </article>
        <article className="ai-quality-family-kpi">
          <span>运行健康</span>
          <strong className={hasRunWarning ? 'is-warn' : 'is-ok'}>{hasRunWarning ? '需留意' : '稳定'}</strong>
          <small>{pendingApprovals > 0 ? `有 ${pendingApprovals} 项草稿待确认` : (hasRunWarning ? '可展开下方查看原因' : '暂无待处理异常')}</small>
        </article>
      </div>

      {onOpenMemories ? (
        <div className="ai-quality-family-shortcuts">
          <button type="button" className="ai-quality-shortcut-btn" onClick={onOpenMemories}>
            <span>管理小灶记住的事</span>
            <span aria-hidden="true">→</span>
          </button>
        </div>
      ) : null}

      <details className="ai-quality-tech-accordion">
        <summary className="ai-quality-tech-summary">
          <span>查看技术诊断（成功率 · 耗时 · 用量与安全限制）</span>
          <svg
            className="ai-quality-tech-caret"
            viewBox="0 0 24 24"
            width="14"
            height="14"
            fill="none"
            stroke="currentColor"
            strokeWidth="2.1"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <polyline points="6 9 12 15 18 9" />
          </svg>
        </summary>
        <div className="ai-quality-tech-body">
          <div className="ai-quality-stats" aria-label="核心表现指标">
            <StatCard
              label="处理成功率"
              value={aiRunSuccessRate(metrics)}
              hint={`${completedRuns}/${metrics.run_count} 次完成`}
            />
            <StatCard
              label="草稿一次通过"
              value={formatAiRate(metrics.operational_metrics.draftFirstPassRate)}
              hint="第一次确认就通过"
            />
            <StatCard
              label="跨步骤完成"
              value={formatAiRate(metrics.operational_metrics.continuationCompletionRate)}
              hint="多步任务顺利完成"
            />
            <StatCard
              label="确认时未修改"
              value={formatAiRate(metrics.operational_metrics.approvalUneditedRate)}
              hint="草稿直接确认"
            />
          </div>

          <div className="ai-quality-block" aria-labelledby="ai-quality-routing-title">
            <div className="ai-quality-block-head">
              <h4 id="ai-quality-routing-title">处理情况</h4>
            </div>
            <div className="ai-quality-signals" aria-label="处理情况指标">
              <SignalItem
                label="处理提醒"
                value={runAlertValue}
                tone={hasRunWarning ? 'danger' : 'success'}
              />
              <SignalItem
                label="常见需求"
                value={
                  topIntent
                    ? `${formatAiMetricLabel(topIntent.key, AI_INTENT_LABELS)} · ${topIntent.count}`
                    : '还没有数据'
                }
              />
              <SignalItem
                label="常用能力"
                value={
                  topSkill
                    ? `${formatAiMetricLabel(topSkill.key, AI_SKILL_LABELS)} · ${topSkill.count}`
                    : '还没有数据'
                }
              />
              <SignalItem
                label="待关注"
                value={watchValue}
                tone={hasWatchItem ? 'warning' : 'neutral'}
              />
            </div>
          </div>

          <div className="ai-quality-block" aria-labelledby="ai-quality-token-title">
            <div className="ai-quality-block-head ai-quality-block-head-row">
              <div>
                <h4 id="ai-quality-token-title">文本用量</h4>
              </div>
              <div className="ai-quality-window-switch" role="tablist" aria-label="用量统计时间段">
                {AI_TOKEN_USAGE_WINDOWS.map((window) => {
                  const selected = tokenWindow === window.key;
                  return (
                    <button
                      key={window.key}
                      type="button"
                      role="tab"
                      aria-selected={selected}
                      className={selected ? 'is-active' : undefined}
                      onClick={() => setTokenWindow(window.key)}
                    >
                      {window.label}
                    </button>
                  );
                })}
              </div>
            </div>
            <div className="ai-quality-token-summary">
              <div>
                <span>总用量</span>
                <strong>{formatAiTokenCount(selectedTokenUsage.totalTokens)}</strong>
                <small>{tokenHint}</small>
              </div>
              <div className="ai-quality-minis" aria-label={`${tokenWindow} 用量明细`}>
                <MiniMetric label="输入" value={formatAiTokenCount(selectedTokenUsage.inputTokens)} />
                <MiniMetric label="输出" value={formatAiTokenCount(selectedTokenUsage.outputTokens)} />
                <MiniMetric label="缓存" value={formatAiTokenCount(selectedTokenUsage.cachedTokens)} />
              </div>
            </div>
          </div>

          <div className="ai-quality-block" aria-labelledby="ai-quality-performance-title">
            <div className="ai-quality-block-head">
              <h4 id="ai-quality-performance-title">耗时表现</h4>
            </div>
            <div className="ai-quality-minis" aria-label="耗时表现指标">
              <MiniMetric label="模型服务" value={providerValue} />
              <MiniMetric label="工具处理" value={toolValue} />
              <MiniMetric label="自动处理" value={scriptValue} />
            </div>
          </div>

          <div className="ai-quality-block is-soft" aria-labelledby="ai-quality-guardrails-title">
            <div className="ai-quality-block-head">
              <h4 id="ai-quality-guardrails-title">安全限制</h4>
            </div>
            <div className="ai-quality-minis" aria-label="AI 安全检查次数">
              <MiniMetric
                label="异常身份拦截"
                value={`${metrics.operational_metrics.invalidIdentityRejectedCount} 次`}
              />
              <MiniMetric
                label="连续处理限制"
                value={`${metrics.operational_metrics.continuationRejectedCount} 次`}
              />
              <MiniMetric
                label="工具处理超限"
                value={`${metrics.operational_metrics.toolBudgetExhaustedCount} 次`}
              />
            </div>
            <p className="ai-quality-note">用于复核近期 AI 处理，不等同于推荐准确率。</p>
          </div>
        </div>
      </details>
    </section>
  );
}
