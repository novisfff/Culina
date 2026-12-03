import type { ReactNode } from 'react';
import { FoodDiscoverSurface } from './FoodDiscoverSurface';

export type FoodWorkspaceDiscoverViewProps = {
  desktopContent: ReactNode;
  mobileContent: ReactNode;
  isPhoneViewport?: boolean;
  loading: boolean;
  errorMessage: string | null;
  onRetry?: () => void;
  isEmpty: boolean;
  onCreateFood: () => void;
};

/** Owns the responsive discover surface; the workspace only prepares its data and actions. */
export function FoodWorkspaceDiscoverView({
  desktopContent,
  mobileContent,
  isPhoneViewport,
  loading,
  errorMessage,
  onRetry,
  isEmpty,
  onCreateFood,
}: FoodWorkspaceDiscoverViewProps) {
  return (
    <FoodDiscoverSurface
      desktopContent={desktopContent}
      mobileContent={mobileContent}
      isPhoneViewport={isPhoneViewport}
      loading={loading}
      errorMessage={errorMessage}
      onRetry={onRetry}
      isEmpty={isEmpty}
      onCreateFood={onCreateFood}
    />
  );
}
