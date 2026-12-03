import type { ReactNode } from 'react';

export type OptionChip<T extends string> = {
  value: T;
  label: string;
  description?: string;
  icon?: ReactNode;
  disabled?: boolean;
};

export type OptionChipGroupProps<T extends string> = {
  ariaLabel: string;
  value: T;
  options: readonly OptionChip<T>[];
  onChange: (value: T) => void;
  size?: 'small' | 'medium' | 'large';
  className?: string;
};

export function OptionChipGroup<T extends string>({
  ariaLabel,
  value,
  options,
  onChange,
  size = 'medium',
  className,
}: OptionChipGroupProps<T>) {
  return (
    <div
      className={['ui-option-chip-group', `size-${size}`, className].filter(Boolean).join(' ')}
      role="radiogroup"
      aria-label={ariaLabel}
    >
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          role="radio"
          aria-checked={option.value === value}
          disabled={option.disabled}
          className={option.value === value ? 'ui-option-chip is-selected' : 'ui-option-chip'}
          onClick={() => onChange(option.value)}
        >
          {option.icon ? <span className="ui-option-chip-icon" aria-hidden="true">{option.icon}</span> : null}
          <span>{option.label}</span>
          {option.description ? <small>{option.description}</small> : null}
        </button>
      ))}
    </div>
  );
}
