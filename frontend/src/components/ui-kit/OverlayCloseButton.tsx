import { forwardRef, type ButtonHTMLAttributes } from 'react';

export type OverlayCloseButtonProps = Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'children'> & {
  /** Surface context: 'light' for standard modals/drawers/sheets, 'dark' for dark image lightboxes. */
  surface?: 'light' | 'dark';
  /** 'header' optically aligns the 34/36px visual cap flush to header padding while preserving the 44px hit box. */
  edgeAlign?: 'header' | 'inline';
  /** Optional extra class name forwarded to the inner visual circle cap. */
  iconClassName?: string;
};

/**
 * Canonical Culina overlay close button.
 * Outer button keeps a 44x44px (var(--tap-min)) transparent touch/click target;
 * inner visual circle cap renders at 36px (desktop/dark lightbox) or 34px (mobile)
 * with a crisp 16px × icon so all current and future overlays stay visually uniform.
 */
export const OverlayCloseButton = forwardRef<HTMLButtonElement, OverlayCloseButtonProps>(
  function OverlayCloseButton(
    {
      surface = 'light',
      edgeAlign = 'inline',
      iconClassName,
      className,
      type = 'button',
      'aria-label': ariaLabel = '关闭弹窗',
      ...rest
    },
    ref,
  ) {
    return (
      <button
        ref={ref}
        type={type}
        aria-label={ariaLabel}
        className={[
          'ui-overlay-close-btn',
          surface === 'dark' ? 'is-dark' : 'is-light',
          edgeAlign === 'header' ? 'is-edge-header' : '',
          className,
        ]
          .filter(Boolean)
          .join(' ')}
        {...rest}
      >
        <span
          className={['ui-overlay-close-cap', iconClassName].filter(Boolean).join(' ')}
          aria-hidden="true"
        >
          <svg viewBox="0 0 24 24" focusable="false">
            <path d="M6.5 6.5 17.5 17.5" />
            <path d="M17.5 6.5 6.5 17.5" />
          </svg>
        </span>
      </button>
    );
  },
);
