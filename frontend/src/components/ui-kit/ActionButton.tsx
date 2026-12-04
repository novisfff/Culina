import type { ButtonHTMLAttributes, ReactNode } from 'react';

export type ActionButtonTone =
  | 'primary'
  | 'secondary'
  | 'tertiary'
  | 'soft'
  | 'danger'
  | 'danger-soft'
  | 'warning-soft';

const TONE_CLASS_MAP: Record<ActionButtonTone, string> = {
  primary: 'solid-button',
  secondary: 'ghost-button',
  tertiary: 'tertiary-button',
  soft: 'soft-button',
  danger: 'danger-button',
  'danger-soft': 'danger-soft-button',
  'warning-soft': 'warning-soft-button',
};

export function ActionButton(
  props: {
    tone?: ActionButtonTone;
    size?: 'default' | 'compact';
    loading?: boolean;
    iconOnly?: boolean;
    className?: string;
    children: ReactNode;
  } & ButtonHTMLAttributes<HTMLButtonElement>
) {
  const {
    tone = 'secondary',
    size = 'default',
    loading = false,
    iconOnly = false,
    className,
    children,
    disabled,
    'aria-busy': ariaBusy,
    ...buttonProps
  } = props;
  const classes = [TONE_CLASS_MAP[tone]];
  if (size === 'compact') {
    classes.push('button-compact');
  }
  if (iconOnly) {
    classes.push('ui-button-icon-only');
  }
  if (className) {
    classes.push(className);
  }
  return (
    <button
      {...buttonProps}
      disabled={disabled || loading}
      aria-busy={loading ? true : ariaBusy}
      className={classes.join(' ')}
    >
      {children}
    </button>
  );
}
