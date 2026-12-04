import type { ReactNode } from 'react';

export type InlineBannerTone = 'info' | 'warning' | 'danger' | 'success';

export type InlineBannerProps = {
  tone?: InlineBannerTone;
  children: ReactNode;
  action?: ReactNode;
  role?: 'status' | 'alert' | 'note';
  className?: string;
};

export function InlineBanner({
  tone = 'info',
  children,
  action,
  role,
  className,
}: InlineBannerProps) {
  const resolvedRole = role ?? (tone === 'danger' ? 'alert' : 'status');
  return (
    <div
      className={['ui-inline-banner', `ui-inline-banner-${tone}`, className].filter(Boolean).join(' ')}
      role={resolvedRole}
    >
      <div className="ui-inline-banner-body">{children}</div>
      {action ? <div className="ui-inline-banner-action">{action}</div> : null}
    </div>
  );
}
