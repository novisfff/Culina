import {
  useEffect,
  useId,
  useRef,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from 'react';
import { ActionButton } from './ActionButton';

type WorkspaceOverlayShellProps = {
  kind: 'drawer' | 'modal';
  size?: 'small' | 'medium' | 'large';
  title: string;
  description?: string;
  eyebrow?: string;
  /** Optional custom header content replacing the default titleblock while keeping the shared close button. */
  headerContent?: ReactNode;
  closeLabel?: ReactNode;
  closeAriaLabel?: string;
  footer?: ReactNode;
  footerInfo?: ReactNode;
  footerActions?: ReactNode;
  className?: string;
  onClose: () => void;
  children: ReactNode;
  /** Optional stable id for the title; used as aria-labelledby target. */
  titleId?: string;
  /** When true, close button and mobile drag-to-dismiss are disabled. */
  busy?: boolean;
  /** When true, hides the header close button and disables drag-to-dismiss (for mandatory gates). */
  hideCloseButton?: boolean;
};

function WorkspaceOverlayShell(props: WorkspaceOverlayShellProps) {
  const shellClassName = props.kind === 'drawer' ? 'workspace-drawer' : 'workspace-modal';
  const sheetClassName = props.kind === 'drawer' ? 'workspace-drawer-sheet' : 'workspace-modal-sheet';
  const sizeClassName = `${shellClassName}-${props.size ?? 'medium'}`;
  const hasFooter = Boolean(props.footer || props.footerInfo || props.footerActions);
  const panelRef = useRef<HTMLElement>(null);
  const dragRef = useRef({ pointerId: -1, startY: 0, startTime: 0, distance: 0 });
  const closeTimerRef = useRef<number | null>(null);
  const removeDragListenersRef = useRef<(() => void) | null>(null);
  const generatedTitleId = useId();
  const titleId = props.titleId ?? generatedTitleId;
  const busy = Boolean(props.busy);

  useEffect(() => () => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
    }
    removeDragListenersRef.current?.();
  }, []);

  function resetDragPosition() {
    const panel = panelRef.current;
    if (!panel) {
      return;
    }
    panel.style.transition = 'transform 220ms cubic-bezier(0.22, 1, 0.36, 1)';
    panel.style.transform = 'translateY(0)';
    window.setTimeout(() => {
      panel.style.removeProperty('transition');
      panel.style.removeProperty('transform');
      panel.style.removeProperty('animation');
    }, 230);
  }

  function updateDragPosition(event: PointerEvent) {
    const panel = panelRef.current;
    if (!panel || dragRef.current.pointerId !== event.pointerId) {
      return;
    }
    event.preventDefault();
    const distance = Math.max(0, event.clientY - dragRef.current.startY);
    dragRef.current.distance = distance;
    panel.style.transform = `translateY(${distance}px)`;
  }

  function finishDrag(event: PointerEvent) {
    const panel = panelRef.current;
    if (!panel || dragRef.current.pointerId !== event.pointerId) {
      return;
    }
    removeDragListenersRef.current?.();
    removeDragListenersRef.current = null;
    const elapsed = Math.max(1, performance.now() - dragRef.current.startTime);
    const velocity = dragRef.current.distance / elapsed;
    const closeDistance = Math.min(120, panel.getBoundingClientRect().height * 0.22);
    const shouldClose = dragRef.current.distance >= closeDistance
      || (dragRef.current.distance >= 36 && velocity >= 0.65);
    dragRef.current.pointerId = -1;

    if (!shouldClose || busy) {
      resetDragPosition();
      return;
    }

    panel.style.transition = 'transform 180ms cubic-bezier(0.4, 0, 1, 1)';
    panel.style.transform = 'translateY(100%)';
    closeTimerRef.current = window.setTimeout(props.onClose, 180);
  }

  function handleDragStart(event: ReactPointerEvent<HTMLDivElement>) {
    if (busy || props.hideCloseButton) {
      return;
    }
    const panel = panelRef.current;
    const root = panel?.closest('.workspace-overlay-root');
    if (!panel || !root || !window.matchMedia('(max-width: 767px)').matches) {
      return;
    }
    // Frame may mark the panel busy even when shell prop is not threaded.
    if (panel.getAttribute('data-workspace-overlay-busy') === 'true') {
      return;
    }
    removeDragListenersRef.current?.();
    dragRef.current = {
      pointerId: event.pointerId,
      startY: event.clientY,
      startTime: performance.now(),
      distance: 0,
    };
    panel.style.animation = 'none';
    panel.style.transition = 'none';
    event.currentTarget.setPointerCapture(event.pointerId);

    const handlePointerMove = (pointerEvent: PointerEvent) => updateDragPosition(pointerEvent);
    const handlePointerEnd = (pointerEvent: PointerEvent) => finishDrag(pointerEvent);
    window.addEventListener('pointermove', handlePointerMove, { passive: false });
    window.addEventListener('pointerup', handlePointerEnd);
    window.addEventListener('pointercancel', handlePointerEnd);
    removeDragListenersRef.current = () => {
      window.removeEventListener('pointermove', handlePointerMove);
      window.removeEventListener('pointerup', handlePointerEnd);
      window.removeEventListener('pointercancel', handlePointerEnd);
    };
  }

  function handleCloseClick() {
    if (busy) return;
    props.onClose();
  }

  return (
    <section
      ref={panelRef}
      data-workspace-overlay-panel="true"
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      className={[shellClassName, 'workspace-overlay-panel', sheetClassName, sizeClassName, props.className].filter(Boolean).join(' ')}
      onClick={(event) => event.stopPropagation()}
    >
      {!props.hideCloseButton ? (
        <div
          className="workspace-overlay-drag-zone"
          aria-hidden="true"
          onPointerDown={handleDragStart}
        >
          <span className="workspace-overlay-drag-handle" />
        </div>
      ) : null}
      <div className="workspace-overlay-head">
        {props.headerContent ?? (
          <div className="workspace-overlay-titleblock">
            {props.eyebrow && <p className="eyebrow">{props.eyebrow}</p>}
            <h3 id={titleId}>{props.title}</h3>
            {props.description && <p className="subtle">{props.description}</p>}
          </div>
        )}
        {!props.hideCloseButton ? (
          <ActionButton
            tone="secondary"
            size="compact"
            type="button"
            className="workspace-overlay-close"
            aria-label={props.closeAriaLabel ?? (typeof props.closeLabel === 'string' ? props.closeLabel : '关闭弹窗')}
            disabled={busy}
            onClick={handleCloseClick}
          >
            <span className="workspace-overlay-close-icon" aria-hidden="true">
              <svg viewBox="0 0 24 24" focusable="false">
                <path d="M6.5 6.5 17.5 17.5" />
                <path d="M17.5 6.5 6.5 17.5" />
              </svg>
            </span>
            <span className="workspace-overlay-close-label">{props.closeLabel ?? '关闭'}</span>
          </ActionButton>
        ) : null}
      </div>
      <div className="workspace-overlay-body">{props.children}</div>
      {hasFooter ? (
        <footer className="workspace-overlay-footer">
          {props.footer ?? (
            <>
              {props.footerInfo ? <div className="workspace-overlay-footer-info">{props.footerInfo}</div> : null}
              {props.footerActions ? <div className="workspace-overlay-footer-actions">{props.footerActions}</div> : null}
            </>
          )}
        </footer>
      ) : null}
    </section>
  );
}

export type WorkspaceOverlayPanelProps = Omit<WorkspaceOverlayShellProps, 'kind'>;

export function WorkspaceDrawer(props: WorkspaceOverlayPanelProps) {
  return <WorkspaceOverlayShell {...props} kind="drawer" />;
}

export function WorkspaceModal(props: WorkspaceOverlayPanelProps) {
  return <WorkspaceOverlayShell {...props} kind="modal" />;
}
