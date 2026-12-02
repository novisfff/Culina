import type { ComponentProps } from 'react';
import { MealEnrichmentModal } from '../../features/meals/MealEnrichmentModal';
import { FoodWorkspaceDialogController } from './FoodWorkspaceDialogController';
import { FoodWorkspaceMealOverlays, type FoodWorkspaceMealOverlaysProps } from './FoodWorkspaceMealOverlays';
import { FoodWorkspacePlanOverlays, type FoodWorkspacePlanOverlaysProps } from './FoodWorkspacePlanOverlays';

type DialogControllerProps = ComponentProps<typeof FoodWorkspaceDialogController>;

export type FoodWorkspaceOperationalOverlaysProps = {
  mealOverlays: FoodWorkspaceMealOverlaysProps;
  detail: NonNullable<DialogControllerProps['detail']>;
  planOverlays: FoodWorkspacePlanOverlaysProps;
  enrichment: ComponentProps<typeof MealEnrichmentModal>;
  scenes: NonNullable<DialogControllerProps['scenes']>;
};

export function FoodWorkspaceOperationalOverlays({
  mealOverlays,
  detail,
  planOverlays,
  enrichment,
  scenes,
}: FoodWorkspaceOperationalOverlaysProps) {
  return (
    <>
      <FoodWorkspaceMealOverlays {...mealOverlays} />
      <FoodWorkspaceDialogController detail={detail} />
      <FoodWorkspacePlanOverlays {...planOverlays} />
      <MealEnrichmentModal {...enrichment} />
      <FoodWorkspaceDialogController scenes={scenes} />
    </>
  );
}
