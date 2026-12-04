import type { ReactNode } from 'react';
import { ShellIcon } from '../../app/shellIcons';

export type MobileWorkspaceTopbarProps = {
  title?: string;
  subtitle?: string;
  onBrandClick?: () => void;
  brandAriaLabel?: string;
  actions?: ReactNode;
  className?: string;
};

export function MobileWorkspaceTopbar({
  title = 'Culina',
  subtitle = '家庭厨房工作台',
  onBrandClick,
  brandAriaLabel,
  actions,
  className,
}: MobileWorkspaceTopbarProps) {
  const brandContent = (
    <>
      <span className="ui-mobile-topbar-logo" aria-hidden="true">
        <ShellIcon name="logo" />
      </span>
      <span className="ui-mobile-topbar-copy">
        <strong>{title}</strong>
        {subtitle ? <small>{subtitle}</small> : null}
      </span>
    </>
  );

  return (
    <div className={['ui-mobile-topbar', className].filter(Boolean).join(' ')}>
      {onBrandClick ? (
        <button
          type="button"
          className="ui-mobile-topbar-brand ui-mobile-topbar-brand-button"
          aria-label={brandAriaLabel ?? `返回${title}`}
          onClick={onBrandClick}
        >
          {brandContent}
        </button>
      ) : (
        <div className="ui-mobile-topbar-brand">{brandContent}</div>
      )}
      {actions ? <div className="ui-mobile-topbar-trailing">{actions}</div> : null}
    </div>
  );
}
