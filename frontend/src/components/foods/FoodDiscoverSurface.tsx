import type { ReactNode } from 'react';
import { ActionButton, EmptyState, StateBlock } from '../ui-kit';

export type FoodDiscoverSurfaceProps = {
  desktopContent: ReactNode;
  mobileContent: ReactNode;
  isPhoneViewport?: boolean;
  loading: boolean;
  errorMessage: string | null;
  onRetry?: () => void;
  isEmpty: boolean;
  onCreateFood: () => void;
};

export function FoodDiscoverSurface(props: FoodDiscoverSurfaceProps) {
  if (props.loading) {
    return <StateBlock status="loading" title="正在准备家庭食物" description="正在加载家庭食物与推荐。" />;
  }

  if (props.errorMessage && props.isEmpty) {
    return (
      <section className="eat-discover-surface" aria-label="发现">
        <StateBlock
          status="error"
          title="食物列表加载失败"
          description={props.errorMessage}
          actionLabel={props.onRetry ? '重试' : undefined}
          onAction={props.onRetry}
        />
      </section>
    );
  }

  return (
    <section className="eat-discover-surface" aria-label="发现">
      {props.errorMessage ? (
        <StateBlock
          status="error"
          title="食物数据刷新失败"
          description={props.errorMessage}
          actionLabel={props.onRetry ? '重试' : undefined}
          onAction={props.onRetry}
        />
      ) : null}
      {props.isEmpty && !props.errorMessage ? (
        <EmptyState
          title="还没有可选的食物"
          description="先添加家常菜、外卖或成品。"
          action={
            <ActionButton tone="primary" type="button" onClick={props.onCreateFood}>
              添加食物
            </ActionButton>
          }
        />
      ) : null}
      {props.isPhoneViewport ? (
        <div className="food-mobile-view">{props.mobileContent}</div>
      ) : (
        <div className="food-desktop-view">{props.desktopContent}</div>
      )}
    </section>
  );
}
