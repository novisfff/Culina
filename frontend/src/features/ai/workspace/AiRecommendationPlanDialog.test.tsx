import React, { act } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createRoot, type Root } from 'react-dom/client';
import type { CreateFoodPlanItemPayload } from '../../../api/types';
import { AiRecommendationPlanDialog } from './AiRecommendationPlanDialog';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

describe('AiRecommendationPlanDialog', () => {
  function renderDialog(props: {
    isSubmitting?: boolean;
    onClose?: () => void;
    onSubmit?: (payload: CreateFoodPlanItemPayload) => Promise<void>;
  } = {}) {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    const onClose = props.onClose ?? vi.fn();
    const onSubmit = props.onSubmit ?? vi.fn(async () => undefined);
    act(() => {
      root?.render(
        <AiRecommendationPlanDialog
          request={{
            messageId: 'message-1',
            partId: 'part-1',
            cardId: 'card-1',
            targetDate: '2026-06-15',
            mealType: 'dinner',
            recommendation: {
              entityType: 'food',
              entityId: 'food-1',
              foodId: 'food-1',
              name: '番茄炒蛋',
              image: null,
              reason: '适合明晚快速准备。',
              evidence: [],
            },
          }}
          isSubmitting={Boolean(props.isSubmitting)}
          onClose={onClose}
          onSubmit={onSubmit}
        />,
      );
    });
    return { onClose, onSubmit, view: container };
  }

  it('prefills the queried date and meal type before creating a plan item', async () => {
    const submitted: CreateFoodPlanItemPayload[] = [];
    renderDialog({
      onSubmit: async (payload) => {
        submitted.push(payload);
      },
    });

    const dateTrigger = document.body.querySelector<HTMLButtonElement>('button.ui-date-picker-trigger');
    expect(dateTrigger?.getAttribute('aria-label')).toContain('计划日期');
    expect(dateTrigger?.textContent).toContain('2026年6月15日');
    expect(document.body.querySelector<HTMLButtonElement>('.ai-recommendation-meal-options button[role="radio"][aria-checked="true"]')?.textContent).toBe('晚餐');
    expect(document.body.querySelector<HTMLTextAreaElement>('textarea.ai-recommendation-plan-note-input')?.value).toBe('来自 AI 推荐：适合明晚快速准备。');
    expect(document.body.querySelector('.ai-recommendation-plan-food .ai-query-card-placeholder.cat-dish')).not.toBeNull();

    await act(async () => {
      document.body.querySelector<HTMLFormElement>('form')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });

    expect(submitted).toEqual([
      {
        food_id: 'food-1',
        plan_date: '2026-06-15',
        meal_type: 'dinner',
        note: '来自 AI 推荐：适合明晚快速准备。',
      },
    ]);
  });

  it('keeps the dialog open and marks modal busy while a plan item is submitting', () => {
    const { onClose } = renderDialog({ isSubmitting: true });

    expect(document.body.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.disabled).toBe(true);
    expect(document.body.querySelector<HTMLButtonElement>('button.ui-date-picker-trigger')?.disabled).toBe(true);

    act(() => document.body.querySelector<HTMLDivElement>('.workspace-overlay-backdrop')?.click());
    act(() => document.body.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.click());
    act(() => document.body.querySelector<HTMLButtonElement>('button.ui-form-actions-secondary')?.click());

    expect(document.body.querySelector('.workspace-overlay-root.ai-recommendation-plan-root')).not.toBeNull();
    expect(onClose).not.toHaveBeenCalled();
  });
});
