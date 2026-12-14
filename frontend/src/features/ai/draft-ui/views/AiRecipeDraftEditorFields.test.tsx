import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { AiGeneratedRecipeDraft } from '../../../../api/types';
import { AiRecipeDraftEditorFields } from './AiRecipeDraftEditorFields';
import { recipeDraftFromRecord } from './aiRecipeDraftViewModel';

function makeDraft(): AiGeneratedRecipeDraft {
  return {
    title: '番茄炒蛋',
    servings: 2,
    prep_minutes: 10,
    difficulty: 'easy',
    ingredient_items: [
      { ingredient_id: 'ing-1', ingredient_name: '番茄', quantity: 2, unit: '个', note: '' },
      { ingredient_id: 'ing-2', ingredient_name: '鸡蛋', quantity: 3, unit: '个', note: '' },
    ],
    steps: [
      {
        title: '切配',
        text: '番茄切块，鸡蛋打散。',
        icon: 'tomato',
        summary: '',
        estimated_minutes: 3,
        tip: '',
        key_points: [],
        step_ingredients: [
          { ingredient_name: '番茄', quantity: null, unit: '', note: '切块' },
          { ingredient_name: '鸡蛋', quantity: 3, unit: '个', note: '' },
        ],
      },
    ],
    tips: '',
    scene_tags: ['家常菜'],
    media_ids: [],
  };
}

describe('AiRecipeDraftEditorFields step_ingredients', () => {
  it('renders step_ingredients using AI draft tag classes and initializes empty step_ingredients on addStep', async () => {
    const user = userEvent.setup();
    const onRecipeChange = vi.fn();

    render(
      <AiRecipeDraftEditorFields
        recipe={makeDraft()}
        readonly={false}
        ingredients={[]}
        ingredientOptions={[]}
        onRecipeChange={onRecipeChange}
        onLoadResourceOptions={vi.fn().mockResolvedValue([])}
      />,
    );

    const removeTomatoBtn = screen.getByRole('button', { name: '移除步骤 1 用料 番茄' });
    expect(removeTomatoBtn).toHaveClass('ai-draft-tag-chip', 'is-removable');
    expect(removeTomatoBtn).not.toHaveClass('recipe-editor-step-ing-chip');

    await user.click(screen.getByRole('button', { name: '添加步骤' }));
    const nextAfterAdd = onRecipeChange.mock.calls.at(-1)?.[0] as AiGeneratedRecipeDraft;
    expect(nextAfterAdd.steps).toHaveLength(2);
    expect(nextAfterAdd.steps[1].step_ingredients).toEqual([]);
  });

  it('removes orphaned step_ingredients when removing a recipe ingredient', async () => {
    const user = userEvent.setup();
    const onRecipeChange = vi.fn();

    render(
      <AiRecipeDraftEditorFields
        recipe={makeDraft()}
        readonly={false}
        ingredients={[]}
        ingredientOptions={[]}
        onRecipeChange={onRecipeChange}
        onLoadResourceOptions={vi.fn().mockResolvedValue([])}
      />,
    );

    const removeButtons = screen.getAllByRole('button', { name: '移除食材' });
    await user.click(removeButtons[0]);

    const nextAfterRemove = onRecipeChange.mock.calls.at(-1)?.[0] as AiGeneratedRecipeDraft;
    expect(nextAfterRemove.ingredient_items).toHaveLength(1);
    expect(nextAfterRemove.steps[0].step_ingredients).toEqual([
      { ingredient_name: '鸡蛋', quantity: 3, unit: '个', note: '' },
    ]);
  });

  it('preserves, previews, edits captions, and removes step_images in AI recipe draft cards', async () => {
    const user = userEvent.setup();
    const onRecipeChange = vi.fn();
    const draft = makeDraft();
    draft.steps[0] = {
      ...draft.steps[0],
      text: '1. 加盐抓拌 1~2分钟 至**起胶发黏**\n> 出现白沫不用管',
      step_images: [{ media_id: 'photo-step-1', caption: '起胶状态' }],
    };

    render(
      <AiRecipeDraftEditorFields
        recipe={draft}
        readonly={false}
        ingredients={[]}
        ingredientOptions={[]}
        onRecipeChange={onRecipeChange}
        onLoadResourceOptions={vi.fn().mockResolvedValue([])}
      />,
    );

    // Preview light Markdown inside AI draft card
    await user.click(screen.getByRole('button', { name: '预览排版' }));
    expect(screen.getByText('出现白沫不用管')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '编辑原文' }));

    // Edit step image caption preserves typed spaces through record round-trip
    const captionInput = screen.getByLabelText('步骤 1 第 1 张参考图图注');
    expect(captionInput).toHaveValue('起胶状态');
    await user.type(captionInput, ' ');
    const nextAfterSpace = onRecipeChange.mock.calls.at(-1)?.[0] as AiGeneratedRecipeDraft;
    expect(nextAfterSpace.steps[0].step_images?.[0]?.caption).toBe('起胶状态 ');
    const roundTripped = recipeDraftFromRecord(nextAfterSpace as unknown as Record<string, unknown>);
    expect(roundTripped.steps[0].step_images?.[0]?.caption).toBe('起胶状态 ');

    await user.click(screen.getByRole('button', { name: '移除步骤 1 参考图 1' }));
    const nextAfterRemove = onRecipeChange.mock.calls.at(-1)?.[0] as AiGeneratedRecipeDraft;
    expect(nextAfterRemove.steps[0].step_images).toEqual([]);
  });

  it('remaps previewStepIndices when removing a previewed step so shifted empty steps remain editable', async () => {
    const user = userEvent.setup();
    let draft: AiGeneratedRecipeDraft = {
      ...makeDraft(),
      steps: [
        {
          title: '上浆',
          text: '1. 加盐抓拌起胶',
          icon: 'bowl',
          summary: '',
          estimated_minutes: 3,
          tip: '',
          key_points: [],
          step_ingredients: [],
          step_images: [],
        },
        {
          title: '空白后续步骤',
          text: '',
          icon: 'pan',
          summary: '',
          estimated_minutes: 2,
          tip: '',
          key_points: [],
          step_ingredients: [],
          step_images: [],
        },
      ],
    };

    const view = render(
      <AiRecipeDraftEditorFields
        recipe={draft}
        readonly={false}
        ingredients={[]}
        ingredientOptions={[]}
        onRecipeChange={(next) => {
          draft = next;
          view.rerender(
            <AiRecipeDraftEditorFields
              recipe={draft}
              readonly={false}
              ingredients={[]}
              ingredientOptions={[]}
              onRecipeChange={(updated) => {
                draft = updated;
              }}
              onLoadResourceOptions={vi.fn().mockResolvedValue([])}
            />,
          );
        }}
        onLoadResourceOptions={vi.fn().mockResolvedValue([])}
      />,
    );

    // Switch step 1 into preview mode, then remove step 1
    await user.click(screen.getByRole('button', { name: '预览排版' }));
    expect(screen.queryByLabelText('步骤 1 步骤说明')).not.toBeInTheDocument();
    await user.click(screen.getAllByRole('button', { name: '移除步骤' })[0]!);

    // Shifted empty step 2 (now step 1) MUST render editable textarea, NOT get stuck in empty preview
    expect(screen.getByLabelText('步骤 1 步骤说明')).toBeInTheDocument();
  });
});
