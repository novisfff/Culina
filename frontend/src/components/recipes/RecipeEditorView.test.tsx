import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { mediaApi } from '../../api/mediaApi';
import type { Ingredient, MediaAsset } from '../../api/types';
import { RecipeEditorView } from './RecipeEditorView';
import { RecipeStepImageUploader, type RecipeStepImageDraftItem } from './RecipeStepImageUploader';
import type { RecipeDraftIngredient, RecipeFormState } from './RecipeWorkspaceModel';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

const tomato: Ingredient = {
  id: 'ingredient-tomato',
  family_id: 'family-1',
  name: '番茄',
  category: '蔬菜',
  default_unit: '个',
  unit_conversions: [],
  default_storage: '冷藏',
  default_expiry_mode: 'days',
  default_expiry_days: 3,
  default_low_stock_threshold: 1,
  notes: '',
  image: null,
  created_at: '2026-05-01T10:00:00Z',
  updated_at: '2026-05-01T10:00:00Z',
};

const okra: Ingredient = {
  ...tomato,
  id: 'ingredient-okra',
  name: '秋葵',
  default_unit: '根',
  default_storage: '常温',
};

function buildIngredient(id: string, name: string): Ingredient {
  return {
    ...tomato,
    id,
    name,
  };
}

function recipeForm(): RecipeFormState {
  return {
    title: '',
    servings: '2',
    prepMinutes: '15',
    difficulty: 'easy',
    steps: [],
    tips: '',
    sceneTags: '',
    images: {},
    autoCreateFood: true,
  };
}

function changeInput(input: HTMLInputElement, value: string) {
  act(() => {
    const valueSetter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
    valueSetter?.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

async function renderEditor(options: {
  selectIngredientRow?: ReturnType<typeof vi.fn>;
  updateStepDraft?: ReturnType<typeof vi.fn>;
  form?: RecipeFormState;
  ingredientRows?: RecipeDraftIngredient[];
  ingredients?: Ingredient[];
  recipeDraftError?: string | null;
  showAiDraftAction?: boolean;
  isEditing?: boolean;
  selectedRecipeId?: string | null;
} = {}) {
  const selectIngredientRow = options.selectIngredientRow ?? vi.fn();
  const updateStepDraft = options.updateStepDraft ?? vi.fn();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  await act(async () => {
    root?.render(
      <QueryClientProvider client={queryClient}>
        <RecipeEditorView
          isEditing={options.isEditing ?? false}
          isRecipeAiApplied={false}
          selectedRecipeId={options.selectedRecipeId ?? null}
          form={options.form ?? recipeForm()}
          setForm={vi.fn()}
          ingredientRows={options.ingredientRows ?? [{ id: 'row-1', ingredient_id: '', ingredient_name: '', quantity: '', unit: '个', note: '' }]}
          ingredients={options.ingredients ?? [tomato]}
          sceneTagDraft=""
          setSceneTagDraft={vi.fn()}
          sceneSelectOptions={[]}
          editorSceneTags={[]}
          visibleStepTips={{}}
          editorCoverUrl={null}
          editorCoverAsset={undefined}
          editorIngredientCount={0}
          editorStepCount={0}
          editorCompletionItems={[]}
          editorCompletionPercent={0}
          recipeDraftError={options.recipeDraftError ?? null}
          isRecipeDraftBusy={false}
          recipeImageState={{ isGenerating: false, errorMessage: null }}
          recipeDraftButtonLabel="生成草稿"
          showAiDraftAction={options.showAiDraftAction}
          submitDisabled={false}
          onBack={vi.fn()}
          onSubmit={vi.fn()}
          onDelete={vi.fn()}
          onOpenDraftDialog={vi.fn()}
          updateIngredientRow={vi.fn()}
          selectIngredientRow={selectIngredientRow}
          updateIngredientNote={vi.fn()}
          updateIngredientRequirement={vi.fn()}
          addIngredientRow={vi.fn()}
          removeIngredientRow={vi.fn()}
          updateStepDraft={updateStepDraft}
          getStepKeyPointValues={() => []}
          getStepKeyPointRowCount={() => 1}
          addStepTip={vi.fn()}
          addStepKeyPoint={vi.fn()}
          updateStepKeyPoint={vi.fn()}
          removeStepKeyPoint={vi.fn()}
          commitSceneTagDraft={vi.fn()}
          handleRecipeImageUpload={vi.fn()}
          handleRecipeImageGenerate={vi.fn()}
          resetRecipeImageInput={vi.fn()}
        />
      </QueryClientProvider>
    );
  });
  return { selectIngredientRow, updateStepDraft };
}

async function waitForAssertion(assertion: () => void) {
  let lastError: unknown;
  for (let index = 0; index < 20; index += 1) {
    try {
      assertion();
      return;
    } catch (error) {
      lastError = error;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10);
        await Promise.resolve();
      });
    }
  }
  throw lastError;
}

afterEach(() => {
  act(() => root?.unmount());
  root = null;
  container?.remove();
  container = null;
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('RecipeEditorView ingredient picker', () => {
  it('hides quantity controls for selected presence-only ingredients from search results', async () => {
    await renderEditor({
      ingredients: [tomato],
      ingredientRows: [{
        id: 'row-1',
        ingredient_id: 'ingredient-oil',
        ingredient_name: '食用油',
        quantity: '',
        unit: '毫升',
        note: '',
        quantity_tracking_mode: 'not_track_quantity',
      } as RecipeDraftIngredient],
    });

    expect(container?.textContent).toContain('用量写在步骤或备注里');
    expect(container?.querySelector('.recipe-editor-ingredient-qty-group')).toBeNull();
  });

  it('searches ingredients through the API and selects the returned option', async () => {
    vi.useFakeTimers();
    const getIngredients = vi.spyOn(api, 'getIngredients').mockImplementation(async (params = {}) => (
      params.q ? [okra] : [tomato]
    ));
    const selectIngredientRow = vi.fn();

    await renderEditor({ selectIngredientRow });
    const trigger = container?.querySelector('.recipe-ingredient-picker-trigger');
    expect(trigger).toBeNull();

    const select = container?.querySelector('.recipe-ingredient-picker .ui-searchable-resource-select');
    expect(select).toBeTruthy();

    await act(async () => {
      container?.querySelector<HTMLInputElement>('.recipe-ingredient-picker [role="searchbox"]')?.focus();
    });
    await waitForAssertion(() => {
      expect(getIngredients).toHaveBeenCalledWith({ q: '', limit: 20, offset: 0 });
    });

    expect(container?.querySelector('.recipe-ingredient-picker-search')).toBeNull();
    expect(container?.querySelector('.recipe-ingredient-picker-panel')).toBeNull();
    const input = container?.querySelector<HTMLInputElement>('.recipe-ingredient-picker [role="searchbox"]');
    expect(input).toBeTruthy();

    changeInput(input!, '西');
    changeInput(input!, '西红柿');
    expect(getIngredients).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(299);
    });
    expect(getIngredients).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(getIngredients).toHaveBeenCalledWith({ q: '西红柿', limit: 20, offset: 0 });
    expect(getIngredients).toHaveBeenCalledTimes(2);
    await waitForAssertion(() => {
      expect(document.querySelector('.ui-searchable-resource-select-list')?.textContent).toContain('秋葵');
    });

    const option = Array.from(document.querySelectorAll<HTMLButtonElement>('[role="option"]'))
      .find((button) => button.textContent?.includes('秋葵'));
    await act(async () => {
      option?.click();
    });

    expect(selectIngredientRow).toHaveBeenCalledWith('row-1', okra);
  });

  it('loads the next ingredient page when the picker list reaches the bottom', async () => {
    vi.useFakeTimers();
    const firstPage = Array.from({ length: 20 }, (_, index) => buildIngredient(`ingredient-page-1-${index}`, `食材 ${index + 1}`));
    const nextIngredient = buildIngredient('ingredient-next-page', '下一页食材');
    const getIngredients = vi.spyOn(api, 'getIngredients').mockImplementation(async (params = {}) => (
      params.offset === 20 ? [nextIngredient] : firstPage
    ));

    await renderEditor({ ingredients: [] });
    await act(async () => {
      container?.querySelector<HTMLInputElement>('.recipe-ingredient-picker [role="searchbox"]')?.focus();
    });

    await waitForAssertion(() => {
      expect(document.querySelector('.ui-searchable-resource-select-list')?.textContent).toContain('食材 20');
    });

    const list = document.querySelector<HTMLDivElement>('.ui-searchable-resource-select-list');
    expect(list).not.toBeNull();
    Object.defineProperty(list, 'scrollHeight', { value: 200, configurable: true });
    Object.defineProperty(list, 'clientHeight', { value: 100, configurable: true });
    Object.defineProperty(list, 'scrollTop', { value: 96, configurable: true });

    await act(async () => {
      list?.dispatchEvent(new Event('scroll', { bubbles: true }));
      await Promise.resolve();
    });

    await waitForAssertion(() => {
      expect(getIngredients).toHaveBeenCalledWith({ q: '', limit: 20, offset: 20 });
      expect(document.querySelector('.ui-searchable-resource-select-list')?.textContent).toContain('下一页食材');
    });
  });

  it('always displays save errors even when showAiDraftAction is false and enforces editor semantics', async () => {
    await renderEditor({
      showAiDraftAction: false,
      recipeDraftError: '保存做法失败，请检查食材单位',
      isEditing: true,
      selectedRecipeId: 'recipe-1',
    });

    const alert = container?.querySelector('.recipe-editor-error-banner[role="alert"]');
    expect(alert?.textContent).toContain('保存做法失败，请检查食材单位');
    expect(container?.querySelector('main')).toBeNull();
    expect(container?.querySelector('.recipe-editor-drag-handle')).toBeNull();
    expect(container?.querySelector('.recipe-editor-row-index')?.textContent).toBe('1');
    expect(container?.querySelector<HTMLTextAreaElement>('.recipe-editor-tips-field textarea')?.maxLength).toBe(200);
    expect(container?.querySelectorAll('.recipe-editor-submit-stack .ghost-button')).toHaveLength(1);
  });

  it('allows toggling and editing optional step_ingredients on each step', async () => {
    const updateStepDraft = vi.fn();
    await renderEditor({
      updateStepDraft,
      ingredientRows: [
        { id: 'row-1', ingredient_id: 'ingredient-tomato', ingredient_name: '番茄', quantity: '2', unit: '个', note: '' },
        { id: 'row-2', ingredient_id: 'ingredient-okra', ingredient_name: '秋葵', quantity: '4', unit: '根', note: '' },
      ],
      form: {
        ...recipeForm(),
        steps: [
          {
            id: 'step-1',
            title: '切配',
            summary: '',
            text: '番茄切块，秋葵切段。',
            estimatedMinutes: '3',
            icon: 'tomato',
            tip: '',
            keyPoints: '',
            stepIngredients: [
              { id: 'si-1', ingredient_name: '番茄', quantity: '1', unit: '个', note: '切块' },
            ],
          },
        ],
      },
    });

    const toggleButtons = Array.from(container?.querySelectorAll<HTMLButtonElement>('.recipe-editor-step-ing-chip') ?? []);
    expect(toggleButtons.map((btn) => btn.textContent)).toEqual(['✓ 番茄', '+ 秋葵']);
    expect(toggleButtons[0]?.getAttribute('aria-pressed')).toBe('true');
    expect(toggleButtons[1]?.getAttribute('aria-pressed')).toBe('false');

    await act(async () => {
      toggleButtons[1]?.click();
    });
    expect(updateStepDraft).toHaveBeenCalledWith('step-1', {
      stepIngredients: [
        { id: 'si-1', ingredient_name: '番茄', quantity: '1', unit: '个', note: '切块' },
        expect.objectContaining({ ingredient_name: '秋葵', quantity: '', unit: '根', note: '' }),
      ],
    });

    const noteInput = container?.querySelector<HTMLInputElement>('.recipe-editor-step-ing-note');
    expect(noteInput?.value).toBe('切块');
    changeInput(noteInput!, '去皮切块');
    expect(updateStepDraft).toHaveBeenLastCalledWith('step-1', {
      stepIngredients: [
        { id: 'si-1', ingredient_name: '番茄', quantity: '1', unit: '个', note: '去皮切块' },
      ],
    });
  });

  it('supports light Markdown formatting toolbar, preview toggle, and step reference image captions', async () => {
    const updateStepDraft = vi.fn();
    const longText =
      '向带水的肉片中加入半茶勺盐和半茶勺食用小苏打，上手抓拌1分多钟，借助盐的渗透压让肉片把残余水分完全吃透，直至肉片起胶发黏、摸起来滑溜溜的。接着打入1个鸡蛋清，朝同一个方向不停搅拌1~2分钟，搅至蛋清被肉完全吸收。';
    const form = {
      ...recipeForm(),
      steps: [
        {
          id: 'step-1',
          title: '上浆嫩肉',
          summary: '',
          text: longText,
          estimatedMinutes: '5',
          icon: 'bowl',
          tip: '',
          keyPoints: '',
          stepIngredients: [],
          stepImages: [
            {
              media_id: 'photo-step-1',
              caption: '原图注',
              image: {
                id: 'photo-step-1',
                name: 'step1.webp',
                url: '/media/step1.webp',
                source: 'upload' as const,
                alt: 'step1',
                created_at: '2026-12-14T00:00:00Z',
              },
            },
          ],
        },
      ],
    };

    await renderEditor({ form, updateStepDraft });

    // One-click auto-split button converts dense text into light Markdown
    const autoSplitBtn = Array.from(container?.querySelectorAll('button') ?? []).find((btn) =>
      btn.textContent?.includes('一键拆成小步'),
    );
    expect(autoSplitBtn).toBeDefined();
    await act(async () => {
      autoSplitBtn?.click();
    });
    expect(updateStepDraft).toHaveBeenCalledWith(
      'step-1',
      expect.objectContaining({ text: expect.stringContaining('1. ') }),
    );

    // Preview mode renders rich substeps cleanly
    const previewBtn = Array.from(container?.querySelectorAll('button') ?? []).find((btn) =>
      btn.textContent?.includes('预览效果'),
    );
    expect(previewBtn).toBeDefined();
    await act(async () => {
      previewBtn?.click();
    });
    expect(container?.querySelector('.recipe-editor-step-preview-box')).not.toBeNull();

    // Step image caption updates stepImages draft
    const captionInput = container?.querySelector<HTMLInputElement>('.recipe-editor-step-image-caption');
    expect(captionInput?.value).toBe('原图注');
    await act(async () => {
      changeInput(captionInput!, '起胶状态');
    });
    expect(updateStepDraft).toHaveBeenLastCalledWith('step-1', {
      stepImages: [
        expect.objectContaining({ media_id: 'photo-step-1', caption: '起胶状态' }),
      ],
    });
  });

  it('preserves concurrent caption edits and successful partial uploads in RecipeStepImageUploader', async () => {
    let resolveFirstUpload!: (asset: MediaAsset) => void;
    const firstUploadPromise = new Promise<MediaAsset>((resolve) => {
      resolveFirstUpload = resolve;
    });
    const uploadSpy = vi.spyOn(mediaApi, 'uploadMedia')
      .mockImplementationOnce(() => firstUploadPromise)
      .mockRejectedValueOnce(new Error('网络超时'));

    let currentImages: RecipeStepImageDraftItem[] = [
      {
        media_id: 'existing-1',
        caption: '旧图注',
        image: {
          id: 'existing-1',
          name: 'existing.webp',
          url: '/media/existing.webp',
          source: 'upload',
          alt: 'existing',
          created_at: '2026-12-14T00:00:00Z',
        },
      },
    ];

    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);

    const rerender = () => {
      root?.render(
        <RecipeStepImageUploader
          stepLabel="步骤 1"
          images={currentImages}
          onChange={(next) => {
            currentImages = next;
            rerender();
          }}
        />,
      );
    };

    await act(async () => {
      rerender();
    });

    const fileInput = container.querySelector<HTMLInputElement>('input[type="file"]');
    expect(fileInput).not.toBeNull();
    const file1 = new File(['img-1'], 'one.png', { type: 'image/png' });
    const file2 = new File(['img-2'], 'two.png', { type: 'image/png' });
    Object.defineProperty(fileInput!, 'files', {
      value: [file1, file2],
      configurable: true,
    });

    // Start 2-file upload; do not resolve first upload yet
    act(() => {
      fileInput!.dispatchEvent(new Event('change', { bubbles: true }));
    });

    // Concurrently edit existing image caption while upload #1 is in flight
    const captionInput = container.querySelector<HTMLInputElement>('.recipe-editor-step-image-caption');
    expect(captionInput).not.toBeNull();
    await act(async () => {
      changeInput(captionInput!, '并发修改后的图注');
    });
    expect(currentImages[0]?.caption).toBe('并发修改后的图注');

    // Now resolve upload #1 (upload #2 will fail)
    await act(async () => {
      resolveFirstUpload({
        id: 'uploaded-2',
        name: 'one.png',
        url: '/media/one.png',
        source: 'upload',
        alt: 'one',
        created_at: '2026-12-14T00:00:00Z',
      });
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(uploadSpy).toHaveBeenCalledTimes(2);
    expect(currentImages).toHaveLength(2);
    // Concurrent caption edit must survive upload completion, AND successful file 1 must be kept despite file 2 failing
    expect(currentImages[0]).toEqual(expect.objectContaining({ media_id: 'existing-1', caption: '并发修改后的图注' }));
    expect(currentImages[1]).toEqual(expect.objectContaining({ media_id: 'uploaded-2', caption: '' }));
    expect(container.querySelector('[role="alert"]')?.textContent).toContain('已保留成功上传的 1 张图片');
  });

  it('aborts remaining file uploads on unmount and keeps hidden file input out of tab order', async () => {
    let resolveFirstUpload!: (asset: MediaAsset) => void;
    const firstUploadPromise = new Promise<MediaAsset>((resolve) => {
      resolveFirstUpload = resolve;
    });
    const uploadSpy = vi.spyOn(mediaApi, 'uploadMedia').mockImplementationOnce(() => firstUploadPromise);

    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);

    await act(async () => {
      root?.render(
        <RecipeStepImageUploader
          stepLabel="步骤 1"
          images={[]}
          onChange={vi.fn()}
        />,
      );
    });

    const fileInput = container.querySelector<HTMLInputElement>('input[type="file"]');
    expect(fileInput).not.toBeNull();
    expect(fileInput?.tabIndex).toBe(-1);
    expect(fileInput?.getAttribute('aria-hidden')).toBe('true');

    // Validation failure still clears fileInput.value
    const badFile = new File(['bad'], 'note.txt', { type: 'text/plain' });
    Object.defineProperty(fileInput!, 'files', { value: [badFile], configurable: true });
    await act(async () => {
      fileInput!.dispatchEvent(new Event('change', { bubbles: true }));
    });
    expect(container.querySelector('[role="alert"]')?.textContent).toContain('仅支持');
    expect(fileInput!.value).toBe('');

    // Multi-file upload aborted cleanly if component unmounts before file 1 finishes
    const file1 = new File(['img-1'], 'one.png', { type: 'image/png' });
    const file2 = new File(['img-2'], 'two.png', { type: 'image/png' });
    Object.defineProperty(fileInput!, 'files', { value: [file1, file2], configurable: true });
    act(() => {
      fileInput!.dispatchEvent(new Event('change', { bubbles: true }));
    });
    expect(fileInput!.disabled).toBe(true);

    // Unmount while file 1 is still pending, then resolve file 1
    await act(async () => {
      root?.unmount();
      root = null;
    });
    await act(async () => {
      resolveFirstUpload({
        id: 'uploaded-1',
        name: 'one.png',
        url: '/media/one.png',
        source: 'upload',
        alt: 'one',
        created_at: '2026-12-14T00:00:00Z',
      });
      await Promise.resolve();
      await Promise.resolve();
    });

    // File 2 MUST NOT have been uploaded after unmount
    expect(uploadSpy).toHaveBeenCalledTimes(1);
  });
});
