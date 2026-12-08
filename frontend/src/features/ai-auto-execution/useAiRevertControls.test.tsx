import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  HIGH_IMPACT_REVERT_CONFIRM_RESET_MS,
  computeNextRevertClockDelayMs,
  useAiHighImpactRevertConfirm,
} from './useAiRevertControls';

describe('useAiRevertControls', () => {
  beforeEach(() => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterEach(() => {
    vi.useRealTimers();
    document.body.innerHTML = '';
  });

  it('computes exact minute, final-minute, and expiry boundary delays and stops after expiry', () => {
    const deadline = '2026-12-08T11:00:00.000Z';
    const deadlineMs = Date.parse(deadline);

    // Non-minute aligned (> 60s): hits the next exact minute boundary.
    expect(computeNextRevertClockDelayMs([deadline], deadlineMs - (2 * 60_000 + 25_000))).toBe(25_000);
    // Minute aligned (> 60s): waits one full minute.
    expect(computeNextRevertClockDelayMs([deadline], deadlineMs - 2 * 60_000)).toBe(60_000);
    // Exactly 60_000ms left: ticks in 1ms to cross into "< 1 minute".
    expect(computeNextRevertClockDelayMs([deadline], deadlineMs - 60_000)).toBe(1);
    // Inside final minute: ticks at deadline + 1ms.
    expect(computeNextRevertClockDelayMs([deadline], deadlineMs - 30_000)).toBe(30_001);
    // Exactly at deadline: ticks in 1ms to expire.
    expect(computeNextRevertClockDelayMs([deadline], deadlineMs)).toBe(1);
    // Already expired: returns null (no lingering timers).
    expect(computeNextRevertClockDelayMs([deadline], deadlineMs + 1)).toBeNull();
  });

  it('moves focus to cancel on confirm entry and restores focus to trigger on cancel or 5s timeout', async () => {
    vi.useFakeTimers();
    const container = document.createElement('div');
    document.body.appendChild(container);
    const root = createRoot(container);

    function Harness({ resetKey = 'op-1' }: { resetKey?: string }) {
      const {
        confirming,
        confirmGroupRef,
        triggerBtnRef,
        cancelBtnRef,
        enterConfirm,
        cancelConfirm,
      } = useAiHighImpactRevertConfirm({
        highImpact: true,
        canConfirm: true,
        resetKey,
      });
      return (
        <div ref={confirmGroupRef}>
          {confirming ? (
            <>
              <button type="button" data-testid="confirm">确认撤销</button>
              <button type="button" ref={cancelBtnRef} data-testid="cancel" onClick={cancelConfirm}>取消</button>
            </>
          ) : (
            <button type="button" ref={triggerBtnRef} data-testid="trigger" onClick={enterConfirm}>撤销</button>
          )}
        </div>
      );
    }

    await act(async () => {
      root.render(<Harness />);
    });

    const trigger = container.querySelector<HTMLButtonElement>('[data-testid="trigger"]')!;
    trigger.focus();
    await act(async () => { trigger.click(); });
    const cancel = container.querySelector<HTMLButtonElement>('[data-testid="cancel"]')!;
    expect(document.activeElement).toBe(cancel);

    await act(async () => { cancel.click(); });
    expect(document.activeElement).toBe(container.querySelector('[data-testid="trigger"]'));

    // Re-enter and verify 5s auto-reset restores focus.
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="trigger"]')!.click();
    });
    expect(container.querySelector('[data-testid="confirm"]')).not.toBeNull();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(HIGH_IMPACT_REVERT_CONFIRM_RESET_MS);
    });
    expect(container.querySelector('[data-testid="confirm"]')).toBeNull();
    expect(document.activeElement).toBe(container.querySelector('[data-testid="trigger"]'));

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });
});
