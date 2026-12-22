import type { CompositionEvent, KeyboardEvent, ReactNode, Ref } from 'react';

export type SearchFieldProps = {
  ariaLabel: string;
  placeholder: string;
  value: string;
  onChange: (value: string) => void;
  onClear?: () => void;
  loading?: boolean;
  disabled?: boolean;
  showClear?: boolean;
  className?: string;
  inputId?: string;
  inputClassName?: string;
  inputRef?: Ref<HTMLInputElement>;
  inputRole?: 'searchbox' | 'combobox';
  ariaExpanded?: boolean;
  ariaControls?: string;
  ariaAutocomplete?: 'none' | 'inline' | 'list' | 'both';
  autoFocus?: boolean;
  leadingIcon?: ReactNode;
  leadingIconClassName?: string;
  onCompositionStart?: (event: CompositionEvent<HTMLInputElement>) => void;
  onCompositionEnd?: (event: CompositionEvent<HTMLInputElement>) => void;
  onKeyDown?: (event: KeyboardEvent<HTMLInputElement>) => void;
  onFocus?: () => void;
  onClick?: () => void;
};

function SearchLoadingIndicator(props: { active: boolean; className?: string }) {
  if (!props.active) return null;

  return (
    <span
      className={props.className ? `search-loading-indicator ${props.className}` : 'search-loading-indicator'}
      aria-label="正在搜索"
      role="status"
    />
  );
}

export function SearchField({
  ariaLabel,
  placeholder,
  value,
  onChange,
  onClear,
  loading = false,
  disabled = false,
  showClear = true,
  className,
  inputId,
  inputClassName,
  inputRef,
  inputRole = 'searchbox',
  ariaExpanded,
  ariaControls,
  ariaAutocomplete,
  autoFocus = false,
  leadingIcon,
  leadingIconClassName,
  onCompositionStart,
  onCompositionEnd,
  onKeyDown,
  onFocus,
  onClick,
}: SearchFieldProps) {
  return (
    <div className={['ui-search-field', className, disabled ? 'is-disabled' : ''].filter(Boolean).join(' ')}>
      {leadingIcon ? <span className={['ui-search-field-icon', leadingIconClassName].filter(Boolean).join(' ')} aria-hidden="true">{leadingIcon}</span> : null}
      <input
        id={inputId}
        ref={inputRef}
        className={['ui-search-field-input', inputClassName].filter(Boolean).join(' ')}
        type="search"
        role={inputRole}
        aria-label={ariaLabel}
        aria-expanded={inputRole === 'combobox' ? Boolean(ariaExpanded) : undefined}
        aria-controls={inputRole === 'combobox' ? ariaControls : undefined}
        aria-autocomplete={inputRole === 'combobox' ? ariaAutocomplete ?? 'list' : undefined}
        placeholder={placeholder}
        value={value}
        disabled={disabled}
        autoFocus={autoFocus}
        onChange={(event) => onChange(event.target.value)}
        onCompositionStart={onCompositionStart}
        onCompositionEnd={onCompositionEnd}
        onKeyDown={onKeyDown}
        onFocus={onFocus}
        onClick={onClick}
      />
      <SearchLoadingIndicator active={loading} className="ui-search-field-loading" />
      {value && showClear ? (
        <button type="button" className="ui-search-field-clear" aria-label="清空搜索" onClick={onClear ?? (() => onChange(''))} disabled={disabled}>
          <span aria-hidden="true">×</span>
        </button>
      ) : null}
    </div>
  );
}
