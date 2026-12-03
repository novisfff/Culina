import type { ReactNode } from 'react';
import { IngredientWorkspaceOverlays } from './IngredientWorkspaceOverlays';
import type { OverlayLayerProps } from './IngredientWorkspaceOverlayTypes';

type IngredientWorkspaceFrameProps = {
  noticeToast: ReactNode;
  children: ReactNode;
  overlays: OverlayLayerProps;
};

export function IngredientWorkspaceFrame(props: IngredientWorkspaceFrameProps) {
  return (
    <div className="ingredients-workspace">
      {props.noticeToast}
      {props.children}
      <IngredientWorkspaceOverlays {...props.overlays} />
    </div>
  );
}
