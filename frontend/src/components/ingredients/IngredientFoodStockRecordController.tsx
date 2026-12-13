import type { FormEvent } from 'react';
import type { InventoryOverviewItem, MealType, Recipe, RecordMealTarget } from '../../api/types';
import { MealQuickRecordView } from '../../features/meals/MealQuickRecordView';
import { MealRecordResultBar } from '../../features/meals/MealRecordResultBar';
import {
  buildMealQuickRecordViewProps,
  type CompactMealRecordState,
} from '../../features/meals/useCompactMealRecordController';
import type { MealRecordResult } from '../../features/meals/useMealRecordResultState';
import { formatFoodStockEditableNumber } from '../../lib/foodStockQuantity';
import { IngredientFoodStockDialogs } from './IngredientFoodStockDialogs';
import type { useIngredientFoodStockState } from './useIngredientFoodStockState';

type IngredientFoodStockRecordControllerProps = {
  recipes: Recipe[];
  todayDate: string;
  dateOptions: string[];
  state: ReturnType<typeof useIngredientFoodStockState>;
  quickRecord: CompactMealRecordState<InventoryOverviewItem> | null;
  onCloseQuickRecord: () => void;
  onChangeQuickRecordDate: (date: string) => void;
  onChangeQuickRecordMealType: (mealType: MealType) => void;
  onChangeQuickRecordTarget: (target: RecordMealTarget, selectedCandidateId?: string | null) => void;
  recordResult?: MealRecordResult | null;
  isRevertingRecord?: boolean;
  isRatingRecord?: boolean;
  recordRevertError?: string | null;
  recordRateError?: string | null;
  onRevertRecord?: () => void | Promise<void>;
  onViewRecord?: () => void;
  onRateRecord?: (rating: number | null | undefined) => void | boolean | Promise<void | boolean>;
  onDismissRecord?: () => void;
  isRecordingMeal?: boolean;
  submitCompactFoodRecord: () => void | Promise<void>;
  submitInventoryFollowUp: (event: FormEvent<HTMLFormElement>) => void;
  submitFoodStockDeductDialog: (event: FormEvent<HTMLFormElement>) => void;
  submitFoodStockAdjustDialog: (event: FormEvent<HTMLFormElement>) => void;
};

export function IngredientFoodStockRecordController(props: IngredientFoodStockRecordControllerProps) {
  const {
    inventoryFollowUp,
    setInventoryFollowUp,
    foodStockDeductDialog,
    setFoodStockDeductDialog,
    foodStockAdjustDialog,
    setFoodStockAdjustDialog,
    foodStockSubmitting,
    setFoodStockRestockQuantity,
    setFoodStockRestockExpiryDays,
    setFoodStockRestockSource,
  } = props.state;

  return (
    <>
      <MealRecordResultBar
        result={props.recordResult ?? null}
        isReverting={props.isRevertingRecord}
        isRating={props.isRatingRecord}
        revertError={props.recordRevertError}
        rateError={props.recordRateError}
        onRevert={props.onRevertRecord}
        onView={props.onViewRecord}
        onRate={props.onRateRecord}
        onDismiss={props.onDismissRecord}
      />

      {props.quickRecord ? (
        <MealQuickRecordView
          {...buildMealQuickRecordViewProps({
            record: props.quickRecord,
            recipes: props.recipes,
            dateOptions: props.dateOptions,
            isSubmitting: props.isRecordingMeal,
            overlayRootClassName: 'ingredient-workspace-overlay-root',
            onClose: props.onCloseQuickRecord,
            onDateChange: props.onChangeQuickRecordDate,
            onMealTypeChange: props.onChangeQuickRecordMealType,
            onTargetChange: props.onChangeQuickRecordTarget,
            onSubmit: () => {
              void props.submitCompactFoodRecord();
            },
          })}
          secondaryStockActions={
            props.quickRecord.meta
              ? {
                  onDirectDeduct: () => {
                    const item = props.quickRecord?.meta;
                    if (!item) return;
                    const defaultDeduct =
                      item.quantity && item.quantity > 0
                        ? item.quantity < 1
                          ? formatFoodStockEditableNumber(item.quantity)
                          : '1'
                        : '';
                    props.onCloseQuickRecord();
                    setFoodStockDeductDialog({
                      item,
                      mode: 'consume',
                      stockQuantity: defaultDeduct,
                      error: null,
                    });
                  },
                  onDisposeStock: () => {
                    const item = props.quickRecord?.meta;
                    if (!item) return;
                    const defaultDispose =
                      item.quantity && item.quantity > 0
                        ? formatFoodStockEditableNumber(item.quantity)
                        : '';
                    props.onCloseQuickRecord();
                    setFoodStockDeductDialog({
                      item,
                      mode: 'dispose',
                      disposeReason: '变质过期',
                      stockQuantity: defaultDispose,
                      error: null,
                    });
                  },
                }
              : undefined
          }
        />
      ) : null}

      <IngredientFoodStockDialogs
        todayDate={props.todayDate}
        inventoryFollowUp={inventoryFollowUp}
        foodStockDeductDialog={foodStockDeductDialog}
        foodStockAdjustDialog={foodStockAdjustDialog}
        foodStockSubmitting={foodStockSubmitting}
        setInventoryFollowUp={setInventoryFollowUp}
        setFoodStockDeductDialog={setFoodStockDeductDialog}
        setFoodStockAdjustDialog={setFoodStockAdjustDialog}
        setFoodStockRestockQuantity={setFoodStockRestockQuantity}
        setFoodStockRestockExpiryDays={setFoodStockRestockExpiryDays}
        setFoodStockRestockSource={setFoodStockRestockSource}
        submitInventoryFollowUp={props.submitInventoryFollowUp}
        submitFoodStockDeductDialog={props.submitFoodStockDeductDialog}
        submitFoodStockAdjustDialog={props.submitFoodStockAdjustDialog}
      />
    </>
  );
}
