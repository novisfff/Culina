import type { MealType, Recipe, RecordMealTarget } from '../../api/types';
import { MealQuickRecordView } from '../../features/meals/MealQuickRecordView';
import {
  buildMealQuickRecordViewProps,
  type CompactMealRecordState,
} from '../../features/meals/useCompactMealRecordController';

type Props = {
  record: CompactMealRecordState<undefined> | null;
  recipes: Recipe[];
  dateOptions: string[];
  isRecording?: boolean;
  onClose: () => void;
  onDateChange: (date: string) => void;
  onMealTypeChange: (mealType: MealType) => void;
  onTargetChange: (target: RecordMealTarget, selectedCandidateId?: string | null) => void;
  onSubmit: () => void;
};

export function FoodWorkspaceQuickRecordOverlay(props: Props) {
  if (!props.record) return null;
  const viewProps = buildMealQuickRecordViewProps({
    record: props.record,
    recipes: props.recipes,
    dateOptions: props.dateOptions,
    isSubmitting: props.isRecording,
    overlayRootClassName: 'food-workspace-overlay-root',
    onClose: props.onClose,
    onDateChange: props.onDateChange,
    onMealTypeChange: props.onMealTypeChange,
    onTargetChange: props.onTargetChange,
    onSubmit: props.onSubmit,
  });
  return <MealQuickRecordView {...viewProps} />;
}
