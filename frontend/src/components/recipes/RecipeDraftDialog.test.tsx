// @vitest-environment jsdom

import { act, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type { GenerateRecipeDraftResponse, Ingredient } from '../../api/types';
import { RecipeDraftDialog } from './RecipeDraftDialog';
import { defaultIngredientRows, defaultRecipeForm } from './RecipeWorkspaceModel';
import { useRecipeDraftGeneration } from './useRecipeDraftGeneration';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  vi.restoreAllMocks();
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

function renderDialog() {
  const onClose = vi.fn();
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  act(() => {
    root?.render(
      <RecipeDraftDialog
        aiSourceSummary={[{ label: '菜名', value: '番茄炒蛋' }]}
        form={{ prompt: '清淡少油' }}
        stage="idle"
        statusCopy={{ title: '准备生成', description: '确认后开始补全。' }}
        statusSteps={['生成菜谱', '生成图片']}
        error={null}
        actionLabel="开始生成"
        isBusy={false}
        isImageGenerating={false}
        onChangeForm={vi.fn()}
        onGenerate={vi.fn()}
        onClose={onClose}
      />,
    );
  });
  return { onClose, view: container };
}

function makeDraftResponse(title: string): GenerateRecipeDraftResponse {
  return {
    agent_run_id: `run-${title}`,
    status: 'completed',
    draft: {
      title,
      servings: 2,
      prep_minutes: 15,
      difficulty: 'easy',
      ingredient_items: [
        { ingredient_id: 'ing-tomato', ingredient_name: '番茄', quantity: 2, unit: '个', note: '切块' },
      ],
      steps: [
        { title: '备菜', text: '番茄切块', icon: 'tomato', summary: '切块', estimated_minutes: 5, tip: '', key_points: [] },
        { title: '翻炒', text: '热锅炒香', icon: 'pan', summary: '翻炒', estimated_minutes: 5, tip: '', key_points: [] },
        { title: '出锅', text: '装盘即可', icon: 'plate', summary: '出锅', estimated_minutes: 5, tip: '', key_points: [] },
      ],
      tips: '少油少盐',
      scene_tags: ['快手晚餐'],
      media_ids: [],
    },
  };
}

function HookHarness(props: { resetKey: string; initialTitle?: string }) {
  const [form, setForm] = useState(() => ({ ...defaultRecipeForm(), title: props.initialTitle ?? '' }));
  const [ingredientRows, setIngredientRows] = useState(() => defaultIngredientRows());
  const [isRecipeAiApplied, setIsRecipeAiApplied] = useState(false);

  const ingredients: Ingredient[] = [];
  const draftGen = useRecipeDraftGeneration({
    editor: {
      form,
      setForm,
      ingredientRows,
      setIngredientRows,
      setIsRecipeAiApplied,
    },
    ingredients,
    resetKey: props.resetKey,
  });

  return (
    <div>
      <span data-testid="form-title">{form.title}</span>
      <span data-testid="ai-applied">{String(isRecipeAiApplied)}</span>
      <button type="button" data-testid="open-draft" onClick={draftGen.openDialog}>
        {draftGen.buttonLabel}
      </button>
      {draftGen.isOpen ? <RecipeDraftDialog {...draftGen.dialogProps} /> : null}
    </div>
  );
}

describe('RecipeDraftDialog', () => {
  it('uses the shared workspace overlay frame and closes from overlay controls', () => {
    const { onClose, view } = renderDialog();

    expect(view.querySelector('.workspace-overlay-root')).not.toBeNull();
    expect(view.querySelector('.recipe-ai-draft-modal')).not.toBeNull();
    expect(view.textContent).toContain('AI 补充菜谱');

    act(() => view.querySelector<HTMLDivElement>('.workspace-overlay-backdrop')?.click());
    act(() => view.querySelector<HTMLButtonElement>('.workspace-overlay-close')?.click());
    act(() => view.querySelector<HTMLButtonElement>('button.ui-form-actions-secondary')?.click());

    expect(onClose).toHaveBeenCalledTimes(3);
  });

  it('fills recipe form via useRecipeDraftGeneration and ignores stale responses after resetKey change', async () => {
    let resolveSlow!: (value: GenerateRecipeDraftResponse) => void;
    const slowPromise = new Promise<GenerateRecipeDraftResponse>((resolve) => {
      resolveSlow = resolve;
    });
    const spy = vi
      .spyOn(api, 'generateRecipeDraft')
      .mockResolvedValueOnce(makeDraftResponse('蒜蓉西兰花'))
      .mockReturnValueOnce(slowPromise);

    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);

    act(() => {
      root?.render(<HookHarness resetKey="recipe-1" initialTitle="西兰花" />);
    });

    act(() => container?.querySelector<HTMLButtonElement>('[data-testid="open-draft"]')?.click());
    expect(container.querySelector('.recipe-ai-draft-modal')).not.toBeNull();

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('.recipe-ai-draft-modal-actions .solid-button')?.click();
      await Promise.resolve();
    });

    expect(spy).toHaveBeenCalledTimes(1);
    expect(container.querySelector('[data-testid="form-title"]')?.textContent).toBe('蒜蓉西兰花');
    expect(container.querySelector('[data-testid="ai-applied"]')?.textContent).toBe('true');
    expect(container.querySelector('.recipe-ai-draft-modal')).toBeNull();

    // Reopen and start a slow request, then switch resetKey (simulate switching recipe) before it resolves.
    act(() => container?.querySelector<HTMLButtonElement>('[data-testid="open-draft"]')?.click());
    act(() => {
      container?.querySelector<HTMLButtonElement>('.recipe-ai-draft-modal-actions .solid-button')?.click();
    });
    expect(spy).toHaveBeenCalledTimes(2);

    act(() => {
      root?.render(<HookHarness resetKey="recipe-2" initialTitle="清蒸鲈鱼" />);
    });
    expect(container.querySelector('.recipe-ai-draft-modal')).toBeNull();

    await act(async () => {
      resolveSlow(makeDraftResponse('迟到的旧菜谱'));
      await Promise.resolve();
    });

    // Stale response MUST NOT overwrite the form after resetKey changed.
    expect(container.querySelector('[data-testid="form-title"]')?.textContent).not.toBe('迟到的旧菜谱');
  });
});
