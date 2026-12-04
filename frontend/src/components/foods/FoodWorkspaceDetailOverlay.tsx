import { FoodDetailOverlay, type FoodDetailOverlayProps } from './FoodDetailOverlay';

export type FoodWorkspaceDetailOverlayProps = Omit<
  FoodDetailOverlayProps,
  'overlayRootClassName' | 'ingredients' | 'foods'
> & {
  recipeCards: NonNullable<FoodDetailOverlayProps['recipeCards']>;
};

export function FoodWorkspaceDetailOverlay(props: FoodWorkspaceDetailOverlayProps) {
  return <FoodDetailOverlay {...props} overlayRootClassName="food-workspace-overlay-root" />;
}
