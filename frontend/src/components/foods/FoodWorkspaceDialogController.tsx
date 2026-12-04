import type { ComponentProps } from 'react';
import { FoodSceneDialogs } from './FoodSceneDialogs';
import { FoodWorkspaceDetailOverlay } from './FoodWorkspaceDetailOverlay';

export type FoodWorkspaceDialogControllerProps = {
  detail?: ComponentProps<typeof FoodWorkspaceDetailOverlay>;
  scenes?: ComponentProps<typeof FoodSceneDialogs>;
};

/** Owns the Food workspace's detail & scene overlay composition without owning state or API effects. */
export function FoodWorkspaceDialogController({
  detail,
  scenes,
}: FoodWorkspaceDialogControllerProps) {
  return (
    <>
      {detail ? <FoodWorkspaceDetailOverlay {...detail} /> : null}
      {scenes ? <FoodSceneDialogs {...scenes} /> : null}
    </>
  );
}
