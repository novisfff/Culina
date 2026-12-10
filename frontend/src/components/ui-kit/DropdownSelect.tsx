import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import {
  useFloatingMenuPosition,
  type FloatingMenuAlign,
  type FloatingMenuPlacement,
} from './useFloatingMenuPosition';

export type DropdownSelectOption<T extends string> = {
  value: T;
  label: string;
  description?: string;
  icon?: ReactNode;
};

export type DropdownSelectProps<T extends string> = {
  ariaLabel: string;
  triggerAriaLabel?: string;
  placeholder: string;
  value: T | '';
  options: readonly DropdownSelectOption<T>[];
  onChange: (value: T | '') => void;
  labelPrefix?: string;
  clearOption?: { value: ''; label: string; description?: string; icon?: ReactNode };
  disabled?: boolean;
  className?: string;
  triggerClassName?: string;
  /** Optional focus target key attached to the trigger button. */
  triggerFieldKey?: string;
  menuClassName?: string;
  menuAlign?: FloatingMenuAlign;
  menuMinWidth?: number;
  preferPlacement?: FloatingMenuPlacement;
  leadingIcon?: ReactNode;
};

export function DropdownSelect<T extends string>({
  ariaLabel,
  triggerAriaLabel,
  placeholder,
  value,
  options,
  onChange,
  labelPrefix,
  clearOption,
  disabled = false,
  className,
  triggerClassName,
  triggerFieldKey,
  menuClassName,
  menuAlign = 'start',
  menuMinWidth = 220,
  preferPlacement = 'bottom',
  leadingIcon,
}: DropdownSelectProps<T>) {
  const [isOpen, setIsOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const listboxId = useId();
  const selectedOption = options.find((option) => option.value === value);
  const triggerText = selectedOption
    ? labelPrefix
      ? `${labelPrefix}: ${selectedOption.label}`
      : selectedOption.label
    : placeholder;
  const allOptions = clearOption ? [clearOption, ...options] : options;

  const { style: menuStyle, placement } = useFloatingMenuPosition({
    open: isOpen && !disabled,
    anchorRef: rootRef,
    menuRef,
    minWidth: menuMinWidth,
    maxHeight: 320,
    gap: 6,
    align: menuAlign,
    preferPlacement,
    contentKey: allOptions.length,
    onAnchorHidden: () => setIsOpen(false),
  });

  useEffect(() => {
    if (disabled && isOpen) setIsOpen(false);
  }, [disabled, isOpen]);

  useEffect(() => {
    if (!isOpen) return undefined;

    function handlePointerDown(event: PointerEvent) {
      const target = event.target as Node;
      if (!rootRef.current?.contains(target) && !menuRef.current?.contains(target)) {
        setIsOpen(false);
      }
    }

    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        setIsOpen(false);
      }
    }

    document.addEventListener('pointerdown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown, true);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown, true);
    };
  }, [isOpen]);

  const menuNode = isOpen && !disabled ? (
    <div
      ref={menuRef}
      id={listboxId}
      className={['ui-dropdown-select-menu', 'is-portaled', menuClassName].filter(Boolean).join(' ')}
      data-placement={placement}
      style={menuStyle}
      role="listbox"
      aria-label={ariaLabel}
    >
      {allOptions.map((option) => {
        const selected = option.value === value;
        return (
          <button
            key={option.value || '__clear'}
            type="button"
            className={['ui-dropdown-select-option', selected ? 'is-selected' : ''].filter(Boolean).join(' ')}
            role="option"
            aria-selected={selected}
            onClick={() => {
              onChange(option.value);
              setIsOpen(false);
            }}
          >
            {option.icon ? <span className="ui-dropdown-select-option-icon">{option.icon}</span> : null}
            <span className="ui-dropdown-select-option-copy">
              <strong>{option.label}</strong>
              {option.description ? <small>{option.description}</small> : null}
            </span>
            {selected ? (
              <span className="ui-dropdown-select-option-mark" aria-hidden="true">
                ✓
              </span>
            ) : null}
          </button>
        );
      })}
    </div>
  ) : null;

  return (
    <div
      className={['ui-dropdown-select', className, isOpen ? 'is-open' : '', disabled ? 'is-disabled' : ''].filter(Boolean).join(' ')}
      ref={rootRef}
    >
      <button
        type="button"
        className={['ui-dropdown-select-trigger', triggerClassName].filter(Boolean).join(' ')}
        aria-label={triggerAriaLabel ?? triggerText}
        aria-haspopup="listbox"
        aria-expanded={isOpen}
        aria-controls={isOpen ? listboxId : undefined}
        data-field-key={triggerFieldKey}
        disabled={disabled}
        onClick={() => setIsOpen((current) => !current)}
      >
        {leadingIcon ? <span className="ui-dropdown-select-leading-icon">{leadingIcon}</span> : null}
        <span className="ui-dropdown-select-trigger-label">{triggerText}</span>
        <span className="ui-dropdown-select-chevron" aria-hidden="true" />
      </button>
      {menuNode && typeof document !== 'undefined' ? createPortal(menuNode, document.body) : menuNode}
    </div>
  );
}
