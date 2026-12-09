import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { AiGeneratedRecipeDraft } from '../../../../api/types';
import { AiRecipeDraftEditorFields } from './AiRecipeDraftEditorFields';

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
});
