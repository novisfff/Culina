import {
  asDraftArray,
  asNumber,
  asScalarText,
  asText,
  isDraftRecord,
  type DraftRecord,
} from '../approvals/aiDraftValueUtils';

export type MealLogFoodDraftViewRow = DraftRecord & {
  foodId: string;
  name: string;
  servings: number;
  note: string;
  foodType: string;
  deductStock: boolean;
  stockQuantity: string;
  stockUnit: string;
  stockCurrentQuantity: string;
  stockAfterQuantity: string;
};

export function mealLogFoodsFromDraft(value: unknown): MealLogFoodDraftViewRow[] {
  return asDraftArray(value).map((item) => {
    const deductStock = item.deductStock === true;
    const servings = asNumber(item.servings, 1);
    const rawStockQuantity = item.stockQuantity;
    const stockQuantity = (rawStockQuantity === undefined || rawStockQuantity === null)
      ? (deductStock ? String(servings) : '')
      : asScalarText(rawStockQuantity);
    return {
      ...item,
      foodId: asText(item.foodId) || asText(item.food_id),
      name: asText(item.name) || asText(item.foodName),
      servings,
      note: asText(item.note),
      foodType: asText(item.foodType),
      deductStock,
      stockQuantity,
      stockUnit: asText(item.stockUnit),
      stockCurrentQuantity: asScalarText(item.stockCurrentQuantity),
      stockAfterQuantity: asScalarText(item.stockAfterQuantity),
    };
  });
}

function normalizeMealLogFoodEntryForSubmit(raw: DraftRecord): DraftRecord {
  const next: DraftRecord = { ...raw };
  if ('food_id' in next) {
    if (!asText(next.foodId).trim() && asText(next.food_id).trim()) {
      next.foodId = asText(next.food_id).trim();
    }
    delete next.food_id;
  }

  // Always strip UI / server-only display projections that violate MealLogOpFoodItemInputDraftModel.
  delete next.foodType;
  delete next.stockCurrentQuantity;
  delete next.stockAfterQuantity;

  const deductStock = next.deductStock === true;
  if (!deductStock) {
    delete next.stockQuantity;
    delete next.stockUnit;
    delete next.stockDefaultUnit;
    delete next.stockConversionRatio;
  } else {
    // Preserve non-empty OCC conversion baselines as trimmed strings when deducting stock;
    // drop empty strings so input-envelope validation is not tripped.
    const defaultUnitText = asText(next.stockDefaultUnit).trim();
    if (defaultUnitText) {
      next.stockDefaultUnit = defaultUnitText;
    } else {
      delete next.stockDefaultUnit;
    }
    const ratioText = asScalarText(next.stockConversionRatio).trim();
    if (ratioText) {
      next.stockConversionRatio = ratioText;
    } else {
      delete next.stockConversionRatio;
    }
    const qtyText = asScalarText(next.stockQuantity).trim();
    if (qtyText) {
      next.stockQuantity = qtyText;
    } else {
      const servings = asNumber(next.servings, 1);
      next.stockQuantity = String(servings);
    }
    const unitText = asText(next.stockUnit).trim();
    if (unitText) {
      next.stockUnit = unitText;
    } else {
      delete next.stockUnit;
    }
  }
  return next;
}

export function normalizeMealLogDraftForSubmit(draft: DraftRecord): DraftRecord {
  const payload = isDraftRecord(draft.payload) ? draft.payload : null;
  if (!payload || !Array.isArray(payload.foods)) {
    return draft;
  }
  const normalizedFoods = asDraftArray(payload.foods).map(normalizeMealLogFoodEntryForSubmit);
  return {
    ...draft,
    payload: {
      ...payload,
      foods: normalizedFoods,
    },
  };
}
