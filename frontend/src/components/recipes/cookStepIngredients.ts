import type { CookRecipeShortage, RecipeIngredient, RecipeStep } from '../../api/types/recipe';

export type ResolvedCookStepIngredient = {
  /** Stable key for React lists. */
  key: string;
  /** Matched RecipeIngredient.id for checklist synchronization (null when unlinked free item). */
  recipeIngredientId: string | null;
  /** Matched family Ingredient.id for thumbnail/category lookup. */
  ingredientId: string | null;
  ingredientName: string;
  quantity: number | null;
  unit: string;
  note: string;
  shortage: CookRecipeShortage | null;
  source: 'structured' | 'matched';
};

const CULINARY_OIL_SYNONYMS = ['喷油', '倒油', '热油', '刷油', '少许油', '食用油', '植物油', '花生油', '玉米油', '菜籽油', '橄榄油'];
const CULINARY_SAUCE_SUFFIX = /酱$|汁$|油$/;

export function normalizeStepIngredientKey(name: string): string {
  return name.trim().replace(/[（(][^）)]*[）)]/g, '').replace(/\s+/g, '').toLowerCase();
}

function stripNegatedClauses(text: string): string {
  return text.replace(/(?:不要|不用|无需|不必|别|不|免|切忌|忌)(?:放|加|下|撒|用)[^，。；！？、\n]*/g, '');
}

function buildFallbackTerms(ingredientName: string): string[] {
  const cleaned = ingredientName.trim().replace(/[（(][^）)]*[）)]/g, '').trim();
  if (!cleaned) return [];
  const terms = new Set<string>([cleaned]);
  if (cleaned.includes('油')) {
    CULINARY_OIL_SYNONYMS.forEach((syn) => terms.add(syn));
  }
  if (cleaned.length >= 3) {
    if (cleaned.endsWith('肠')) terms.add(cleaned.slice(0, -1));
    if (cleaned.endsWith('面饼')) {
      terms.add(cleaned.slice(0, -2));
      terms.add('面饼');
      terms.add('冷面');
    }
    if (cleaned.endsWith('瓣') || cleaned.endsWith('头') || cleaned.endsWith('末')) {
      terms.add(cleaned.slice(0, -1));
    }
    if (CULINARY_SAUCE_SUFFIX.test(cleaned) && cleaned.length >= 3) {
      terms.add(cleaned.slice(-2));
    }
  }
  if (cleaned === '大蒜' || cleaned === '蒜瓣' || cleaned === '蒜头') terms.add('蒜');
  if (cleaned === '大葱' || cleaned === '小葱' || cleaned === '香葱') terms.add('葱');
  if (cleaned === '生姜' || cleaned === '老姜') terms.add('姜');
  if (cleaned === '食盐' || cleaned === '细盐') terms.add('盐');
  if (cleaned === '白砂糖' || cleaned === '白糖') terms.add('糖');
  return Array.from(terms).filter((term) => term.length >= 1);
}

function matchesTextTerm(haystack: string, term: string): boolean {
  if (!term) return false;
  if (term.length === 1) {
    // Single-character ingredients (e.g. 蒜, 葱, 姜, 盐, 醋, 糖) must appear cleanly in text
    return haystack.includes(term);
  }
  return haystack.includes(term);
}

function findMatchingRecipeIngredient(
  ingredientName: string,
  recipeIngredients: readonly RecipeIngredient[],
): RecipeIngredient | null {
  const target = normalizeStepIngredientKey(ingredientName);
  if (!target) return null;
  const exact = recipeIngredients.find((item) => normalizeStepIngredientKey(item.ingredient_name) === target);
  if (exact) return exact;
  return (
    recipeIngredients.find((item) => {
      const key = normalizeStepIngredientKey(item.ingredient_name);
      return Boolean(key) && (key.includes(target) || target.includes(key));
    }) ?? null
  );
}

export function resolveCookStepIngredients(args: {
  step: RecipeStep | null;
  recipeIngredients: readonly RecipeIngredient[];
  servingsScale: number;
  shortages?: readonly CookRecipeShortage[];
}): ResolvedCookStepIngredient[] {
  const { step, recipeIngredients, servingsScale, shortages = [] } = args;
  if (!step) return [];

  const scale = Number.isFinite(servingsScale) && servingsScale > 0 ? servingsScale : 1;
  const shortageByRecipeItemId = new Map<string, CookRecipeShortage>();
  const shortageByIngredientId = new Map<string, CookRecipeShortage>();
  const shortageByName = new Map<string, CookRecipeShortage>();
  for (const item of shortages) {
    if (item.recipe_ingredient_id) shortageByRecipeItemId.set(item.recipe_ingredient_id, item);
    if (item.ingredient_id) shortageByIngredientId.set(item.ingredient_id, item);
    const key = normalizeStepIngredientKey(item.ingredient_name);
    if (key) shortageByName.set(key, item);
  }

  const lookupShortage = (matched: RecipeIngredient | null, name: string) =>
    (matched?.id ? shortageByRecipeItemId.get(matched.id) : undefined)
    ?? (matched?.ingredient_id ? shortageByIngredientId.get(matched.ingredient_id) : undefined)
    ?? shortageByName.get(normalizeStepIngredientKey(name))
    ?? null;

  // Priority 1: Structured step_ingredients persisted on RecipeStep
  const structured = (step.step_ingredients ?? []).filter((entry) => entry.ingredient_name?.trim());
  if (structured.length > 0) {
    return structured.map((entry, index) => {
      const cleanName = entry.ingredient_name.trim();
      const matched = findMatchingRecipeIngredient(cleanName, recipeIngredients);
      const hasExplicitQty = typeof entry.quantity === 'number' && Number.isFinite(entry.quantity) && entry.quantity > 0;
      const baseQty = hasExplicitQty ? entry.quantity! : (matched?.quantity ?? null);
      const scaledQty = baseQty !== null ? baseQty * scale : null;
      const unit = (entry.unit ?? '').trim() || matched?.unit || '';
      return {
        key: `${step.id}-si-${index}-${matched?.id ?? cleanName}`,
        recipeIngredientId: matched?.id ?? null,
        ingredientId: matched?.ingredient_id ?? null,
        ingredientName: matched?.ingredient_name ?? cleanName,
        quantity: scaledQty,
        unit,
        note: (entry.note ?? '').trim(),
        shortage: lookupShortage(matched, cleanName),
        source: 'structured',
      };
    });
  }

  // Priority 2: Smart culinary text fallback for legacy recipes without structured step_ingredients
  const haystack = stripNegatedClauses(`${step.title ?? ''} ${step.text ?? ''}`).toLowerCase();
  if (!haystack.trim()) return [];

  const matchedItems: ResolvedCookStepIngredient[] = [];
  for (const item of recipeIngredients) {
    const terms = buildFallbackTerms(item.ingredient_name).map((t) => t.toLowerCase());
    if (terms.some((term) => matchesTextTerm(haystack, term))) {
      matchedItems.push({
        key: `${step.id}-match-${item.id}`,
        recipeIngredientId: item.id,
        ingredientId: item.ingredient_id ?? null,
        ingredientName: item.ingredient_name,
        quantity: item.quantity * scale,
        unit: item.unit,
        note: '',
        shortage: lookupShortage(item, item.ingredient_name),
        source: 'matched',
      });
    }
  }
  return matchedItems;
}
