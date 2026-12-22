import { useEffect, useId, useRef, useState, type ReactNode, type Ref } from 'react';
import type { AppNavigationService } from '../../app/useAppNavigationState';
import { ActionButton, OverlayCloseButton, StateBlock } from '../../components/ui-kit';
import { resolveEatTask, type ResolvedEatTask } from './EatWorkspaceViewModel';
import { buildEatTaskBodies } from './EatTaskBodies';
type EatTaskBodyArgs = Parameters<typeof buildEatTaskBodies>[0];
type EatTaskResolutionArgs = Parameters<typeof resolveEatTask>[0];

const DESKTOP_SIDE_PANEL_QUERY = '(min-width: 1024px)';

function getIsDesktopSidePanel() {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia(DESKTOP_SIDE_PANEL_QUERY).matches
    : false;
}

export type EatWorkspaceProps = {
  navigation: AppNavigationService;
  resolvedTask?: ResolvedEatTask;
  taskResolutionArgs?: EatTaskResolutionArgs;
  liveMessage?: string;
  completionPending?: boolean;
  cookResumePromptOpen?: boolean;
  onRetryTask?: () => void;
  discoverContent?: ReactNode;
  historyContent?: ReactNode;
  /** Optional focused task body for food/plan/meal/cook/ready-recipe kinds. */
  foodTaskContent?: ReactNode;
  planTaskContent?: ReactNode;
  mealTaskContent?: ReactNode;
  recipeTaskContent?: ReactNode;
  cookTaskContent?: ReactNode;
  mealCreateContent?: ReactNode;
  /** Route-owned adapter inputs; keeps task body construction out of the app shell. */
  taskBodyArgs?: Omit<EatTaskBodyArgs, 'resolvedTask'>;
};

function returnLabel(view: AppNavigationService['state']['eat']['baseView']): string {
  if (view === 'history') return '返回用餐记录';
  return '返回发现';
}

function taskReturnView(task: AppNavigationService['state']['eat']['task']): AppNavigationService['state']['eat']['baseView'] {
  return task?.returnTo ?? 'discover';
}

function renderBaseView(props: EatWorkspaceProps): ReactNode {
  if (props.navigation.state.eat.baseView === 'history') {
    return props.historyContent ?? null;
  }

  return (
    <>
      {props.discoverContent ?? null}
    </>
  );
}

type TaskShellProps = {
  title: string;
  headingRef: Ref<HTMLHeadingElement>;
  onClose: () => void;
  completionPending?: boolean;
  children: ReactNode;
  footerActions?: ReactNode;
  closeLabel?: string;
};

/**
 * Shared task panel: one close path for drawer/back/Escape, blocked while completionPending.
 * Reuses overlay visual classes without WorkspaceOverlayFrame focus lifecycle — Task 2 owns
 * heading focus via registerTaskHeading and restore-to-base. No auto-focus / restore here.
 */
function EatTaskShell(props: TaskShellProps) {
  const pending = Boolean(props.completionPending);
  const titleId = useId();
  const panelRef = useRef<HTMLElement>(null);
  const onCloseRef = useRef(props.onClose);
  const pendingRef = useRef(pending);
  const [isDesktopSidePanel, setIsDesktopSidePanel] = useState(getIsDesktopSidePanel);
  const isModalOverlay = !isDesktopSidePanel;

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mediaQuery = window.matchMedia(DESKTOP_SIDE_PANEL_QUERY);
    const handleChange = () => setIsDesktopSidePanel(mediaQuery.matches);
    handleChange();
    mediaQuery.addEventListener('change', handleChange);
    return () => mediaQuery.removeEventListener('change', handleChange);
  }, []);

  useEffect(() => {
    onCloseRef.current = props.onClose;
  }, [props.onClose]);

  useEffect(() => {
    pendingRef.current = pending;
  }, [pending]);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Tab' && isModalOverlay && panelRef.current) {
        const focusable = Array.from(
          panelRef.current.querySelectorAll<HTMLElement>(
            'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])',
          ),
        ).filter((element) => element.tabIndex >= 0);
        if (focusable.length === 0) return;
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
        return;
      }
      if (event.key !== 'Escape') return;
      if (pendingRef.current) {
        event.preventDefault();
        event.stopPropagation();
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      onCloseRef.current();
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [isModalOverlay]);

  return (
    <div
      className="workspace-overlay-root eat-task-overlay"
      data-busy={pending ? 'true' : undefined}
    >
      <div
        className="workspace-overlay-backdrop"
        onClick={() => {
          if (pendingRef.current) return;
          onCloseRef.current();
        }}
      />
      <section
        ref={panelRef}
        className="eat-task-panel workspace-modal workspace-overlay-panel workspace-modal-sheet"
        data-workspace-overlay-panel="true"
        data-workspace-overlay-busy={pending ? 'true' : 'false'}
        role="dialog"
        aria-modal={isModalOverlay ? 'true' : undefined}
        aria-labelledby={titleId}
      >
        <header className="eat-task-header">
          <h2 id={titleId} ref={props.headingRef} className="eat-task-heading" tabIndex={-1}>
            {props.title}
          </h2>
          <OverlayCloseButton
            surface="light"
            edgeAlign="header"
            className="workspace-overlay-close eat-task-close"
            iconClassName="workspace-overlay-close-icon"
            aria-label={props.closeLabel ?? '关闭'}
            disabled={pending}
            onClick={() => {
              if (!pending) props.onClose();
            }}
          />
        </header>
        <div className="eat-task-body">{props.children}</div>
        {props.footerActions ? (
          <footer className="eat-task-action-bar">{props.footerActions}</footer>
        ) : null}
      </section>
    </div>
  );
}

function RelationErrorTask(props: {
  title: string;
  description: string;
  returnLabel: string;
  headingRef: Ref<HTMLHeadingElement>;
  onClose: () => void;
  completionPending?: boolean;
}) {
  const pending = Boolean(props.completionPending);
  return (
    <EatTaskShell
      title={props.title}
      headingRef={props.headingRef}
      onClose={props.onClose}
      completionPending={props.completionPending}
      footerActions={
        <ActionButton
          tone="primary"
          type="button"
          disabled={pending}
          onClick={() => {
            if (!pending) props.onClose();
          }}
        >
          {props.returnLabel}
        </ActionButton>
      }
    >
      <p className="eat-task-relation-copy">{props.description}</p>
    </EatTaskShell>
  );
}

function renderResolvedTask(
  props: EatWorkspaceProps & { resolvedTask: ResolvedEatTask },
  options: { headingRef: Ref<HTMLHeadingElement> },
): ReactNode {
  const resolved = props.resolvedTask;
  if (resolved.kind === 'none') {
    return null;
  }

  const onClose = props.navigation.closeTask;
  const backLabel = returnLabel(taskReturnView(props.navigation.state.eat.task));
  const pending = props.completionPending;

  if (resolved.kind === 'loading') {
    return (
      <EatTaskShell
        title={resolved.label}
        headingRef={options.headingRef}
        onClose={onClose}
        completionPending={pending}
      >
        <StateBlock status="loading" title="请稍候" description="正在准备内容。" />
      </EatTaskShell>
    );
  }

  if (resolved.kind === 'load-error') {
    return (
      <EatTaskShell
        title={resolved.label}
        headingRef={options.headingRef}
        onClose={onClose}
        completionPending={pending}
        footerActions={
          <>
            {props.onRetryTask ? (
              <ActionButton
                tone="primary"
                type="button"
                disabled={Boolean(pending)}
                onClick={() => {
                  if (!pending) props.onRetryTask?.();
                }}
              >
                重试
              </ActionButton>
            ) : null}
            <ActionButton
              tone={props.onRetryTask ? 'secondary' : 'primary'}
              type="button"
              disabled={Boolean(pending)}
              onClick={() => {
                if (!pending) onClose();
              }}
            >
              {backLabel}
            </ActionButton>
          </>
        }
      >
        <StateBlock
          status="error"
          title={resolved.label}
          description="内容暂时加载失败，可以重试或返回。这不一定表示内容已被删除。"
        />
      </EatTaskShell>
    );
  }

  if (resolved.kind === 'recipe-food-missing' || resolved.kind === 'recipe-food-ambiguous') {
    return (
      <RelationErrorTask
        title="这份做法对应的家常菜信息不完整"
        description={
          resolved.kind === 'recipe-food-ambiguous'
            ? `「${resolved.recipe.title}」对应了多道家常菜，暂时不能开始做或加入餐食计划。`
            : `「${resolved.recipe.title}」还没有对应的家常菜，暂时只能查看说明，不能开始做。`
        }
        returnLabel={backLabel}
        headingRef={options.headingRef}
        onClose={onClose}
        completionPending={pending}
      />
    );
  }

  if (resolved.kind === 'recipe-not-found') {
    return (
      <RelationErrorTask
        title="这份做法已经不存在"
        description="它可能已被家庭成员删除或更新。"
        returnLabel={backLabel}
        headingRef={options.headingRef}
        onClose={onClose}
        completionPending={pending}
      />
    );
  }

  if (resolved.kind === 'plan-not-found') {
    return (
      <RelationErrorTask
        title="这条餐食安排已不存在"
        description="它可能已被家庭成员删除或更新。"
        returnLabel={backLabel}
        headingRef={options.headingRef}
        onClose={onClose}
        completionPending={pending}
      />
    );
  }

  if (resolved.kind === 'meal-not-found') {
    return (
      <RelationErrorTask
        title="这餐记录已经不存在"
        description="它可能已被家庭成员删除或更新。"
        returnLabel={backLabel}
        headingRef={options.headingRef}
        onClose={onClose}
        completionPending={pending}
      />
    );
  }

  if (resolved.kind === 'food-not-found') {
    return (
      <RelationErrorTask
        title="这份家常菜已经不存在"
        description="它可能已被家庭成员删除或更新。"
        returnLabel={backLabel}
        headingRef={options.headingRef}
        onClose={onClose}
        completionPending={pending}
      />
    );
  }

  if (resolved.kind === 'food') {
    // Full-chrome body (e.g. FoodDetailDrawer) owns its overlay; skip the task shell.
    if (props.foodTaskContent) {
      return props.foodTaskContent;
    }
    return (
      <EatTaskShell
        title={resolved.food.name || '家常菜详情'}
        headingRef={options.headingRef}
        onClose={onClose}
        completionPending={pending}
      >
        <StateBlock
          status="empty"
          title={resolved.food.name}
          description="暂时无法显示详细内容，请返回后重试。"
        />
      </EatTaskShell>
    );
  }

  if (resolved.kind === 'ready-recipe') {
    if (props.recipeTaskContent) {
      return props.recipeTaskContent;
    }
    return (
      <EatTaskShell
        title="做法"
        headingRef={options.headingRef}
        onClose={onClose}
        completionPending={pending}
      >
        <StateBlock status="empty" title="做法" description="暂时无法显示详细内容，请返回后重试。" />
      </EatTaskShell>
    );
  }

  if (resolved.kind === 'plan') {
    if (props.planTaskContent) {
      return props.planTaskContent;
    }
    return (
      <EatTaskShell
        title={resolved.item.food_name || '餐食安排'}
        headingRef={options.headingRef}
        onClose={onClose}
        completionPending={pending}
      >
        <StateBlock
          status="empty"
          title={resolved.item.food_name}
          description="暂时无法显示详细内容，请返回后重试。"
        />
      </EatTaskShell>
    );
  }

  if (resolved.kind === 'cook') {
    if (props.cookTaskContent) {
      return props.cookTaskContent;
    }
    return (
      <EatTaskShell
        title={resolved.recipe.title || '做菜'}
        headingRef={options.headingRef}
        onClose={onClose}
        completionPending={pending}
      >
        <StateBlock
          status="empty"
          title={resolved.recipe.title}
          description="暂时无法显示详细内容，请返回后重试。"
        />
      </EatTaskShell>
    );
  }

  if (resolved.kind === 'meal-create') {
    if (props.mealCreateContent) {
      return props.mealCreateContent;
    }
    return (
      <EatTaskShell
        title="记录一餐"
        headingRef={options.headingRef}
        onClose={onClose}
        completionPending={pending}
      >
        <StateBlock status="empty" title="记录一餐" description="记录表单暂时无法使用，请返回后重试。" />
      </EatTaskShell>
    );
  }

  if (resolved.kind === 'meal') {
    if (props.mealTaskContent) {
      return props.mealTaskContent;
    }
    return (
      <EatTaskShell
        title="这餐详情"
        headingRef={options.headingRef}
        onClose={onClose}
        completionPending={pending}
      >
        <StateBlock status="empty" title="这餐详情" description="暂时无法显示详细内容，请返回后重试。" />
      </EatTaskShell>
    );
  }

  return null;
}

/**
 * Lightweight composition boundary for the unified eating workspace.
 * Owns base-view slots, resolved-task rendering, and focus targets.
 * Does not own domain mutations, recommendations, or query fetching.
 */
export function EatWorkspace(props: EatWorkspaceProps) {
  const resolvedTask = props.taskResolutionArgs
    ? resolveEatTask(props.taskResolutionArgs)
    : props.resolvedTask ?? { kind: 'none' as const };
  const taskBodies = props.taskBodyArgs
    ? buildEatTaskBodies({ ...props.taskBodyArgs, resolvedTask })
    : {};
  const taskContentProps = {
    foodTaskContent: props.foodTaskContent ?? taskBodies.foodTaskContent,
    planTaskContent: props.planTaskContent ?? taskBodies.planTaskContent,
    mealTaskContent: props.mealTaskContent ?? taskBodies.mealTaskContent,
    recipeTaskContent: props.recipeTaskContent ?? taskBodies.recipeTaskContent,
    cookTaskContent: props.cookTaskContent ?? taskBodies.cookTaskContent,
    mealCreateContent: props.mealCreateContent ?? taskBodies.mealCreateContent,
  };
  const resolvedProps: EatWorkspaceProps & { resolvedTask: ResolvedEatTask } = { ...props, resolvedTask, ...taskContentProps };
  if (resolvedTask.kind === 'cook') {
    return (
      <main className="eat-workspace eat-workspace-cook-mode recipe-workspace recipe-workspace-cook-mode">
        {props.cookResumePromptOpen ? (
          <section
            className="eat-workspace-cook-background"
            aria-hidden="true"
            {...({ inert: '' } as Record<string, string>)}
          >
            {props.discoverContent ?? null}
          </section>
        ) : null}
        {renderResolvedTask(resolvedProps, {
          headingRef: props.navigation.registerTaskHeading as Ref<HTMLHeadingElement>,
        })}
        <div className="sr-only" aria-live="polite">
          {props.liveMessage ?? ''}
        </div>
      </main>
    );
  }

  return (
    <main className="eat-workspace">
      <div className="eat-workspace-layout">
        <section
          ref={props.navigation.registerBaseViewFocusTarget}
          className="eat-workspace-base"
          tabIndex={-1}
          aria-label="当前吃什么列表"
        >
          {renderBaseView(resolvedProps)}
        </section>

        {renderResolvedTask(resolvedProps, {
          headingRef: props.navigation.registerTaskHeading as Ref<HTMLHeadingElement>,
        })}
      </div>

      <div className="sr-only" aria-live="polite">
        {props.liveMessage ?? ''}
      </div>
    </main>
  );
}
