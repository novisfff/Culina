import { useEffect, useRef, useState, type CompositionEvent, type FocusEvent, type KeyboardEvent, type ReactNode, type Ref, type UIEvent } from 'react';
import { createPortal } from 'react-dom';
import { SearchField } from './SearchField';
import { useFloatingMenuPosition } from './useFloatingMenuPosition';

function useIsCompactViewport(): boolean {
  const [isCompact, setIsCompact] = useState<boolean>(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return false;
    }
    return window.matchMedia('(max-width: 767px)').matches;
  });

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return undefined;
    }
    const mediaQuery = window.matchMedia('(max-width: 767px)');
    const sync = () => setIsCompact(mediaQuery.matches);
    sync();
    mediaQuery.addEventListener?.('change', sync);
    return () => mediaQuery.removeEventListener?.('change', sync);
  }, []);

  return isCompact;
}

export type SearchableResourceOption<T extends string> = {
  id: T;
  label: string;
  description?: string;
  image?: ReactNode;
  disabled?: boolean;
};

export type SearchableResourceSelectProps<T extends string> = {
  ariaLabel: string;
  placeholder: string;
  value: T | '';
  query: string;
  options: readonly SearchableResourceOption<T>[];
  onQueryChange: (value: string) => void;
  onChange: (value: T) => void;
  loading?: boolean;
  loadingMore?: boolean;
  hasMore?: boolean;
  emptyText?: string;
  disabled?: boolean;
  listOpen?: boolean;
  showSearch?: boolean;
  showClear?: boolean;
  presentation?: 'inline' | 'popover';
  mobilePresentation?: 'inline' | 'popover';
  className?: string;
  searchClassName?: string;
  searchInputId?: string;
  searchInputClassName?: string;
  searchInputRef?: Ref<HTMLInputElement>;
  listClassName?: string;
  optionClassName?: string | ((option: SearchableResourceOption<T>, selected: boolean) => string | undefined);
  loadMoreText?: string;
  loadingMoreText?: string;
  leadingIcon?: ReactNode;
  onLoadMore?: () => void;
  onSearchFocus?: () => void;
  onSearchClick?: () => void;
  onSearchBlur?: () => void;
  onSearchClear?: () => void;
  onSearchCompositionStart?: (event: CompositionEvent<HTMLInputElement>) => void;
  onSearchCompositionEnd?: (event: CompositionEvent<HTMLInputElement>) => void;
  onSearchKeyDown?: (event: KeyboardEvent<HTMLInputElement>) => void;
};

export function SearchableResourceSelect<T extends string>({
  ariaLabel,
  placeholder,
  value,
  query,
  options,
  onQueryChange,
  onChange,
  loading = false,
  loadingMore = false,
  hasMore = false,
  emptyText = '没有匹配结果',
  disabled = false,
  listOpen = true,
  showSearch = true,
  showClear = true,
  presentation = 'inline',
  mobilePresentation = 'inline',
  className,
  searchClassName,
  searchInputId,
  searchInputClassName,
  searchInputRef,
  listClassName,
  optionClassName,
  loadMoreText = '加载更多',
  loadingMoreText = '正在加载更多…',
  leadingIcon,
  onLoadMore,
  onSearchFocus,
  onSearchClick,
  onSearchBlur,
  onSearchClear,
  onSearchCompositionStart,
  onSearchCompositionEnd,
  onSearchKeyDown,
}: SearchableResourceSelectProps<T>) {
  const rootRef = useRef<HTMLDivElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const dismissedByPointerRef = useRef(false);
  const pointerInsideRef = useRef(false);
  const pointerResetTimerRef = useRef<number | null>(null);
  const loadMoreArmedRef = useRef(true);
  const loadMoreRequestLockedRef = useRef(false);
  const previousOptionsLengthRef = useRef(options.length);
  const wasLoadingMoreRef = useRef(loadingMore);
  const isCompactViewport = useIsCompactViewport();
  const effectivePresentation = presentation === 'popover' && isCompactViewport && mobilePresentation === 'inline'
    ? 'inline'
    : presentation;
  const inlineLoadingOnly = effectivePresentation === 'inline' && loading && options.length === 0;
  const isPopoverOpen = effectivePresentation === 'popover' && listOpen && !inlineLoadingOnly;

  const { style: popoverStyle, placement: popoverPlacement } = useFloatingMenuPosition({
    open: isPopoverOpen,
    anchorRef: rootRef,
    menuRef: listRef,
    minWidth: 240,
    maxHeight: 260,
    gap: 6,
    contentKey: `${options.length}:${loading ? 1 : 0}:${hasMore ? 1 : 0}:${loadingMore ? 1 : 0}`,
    onAnchorHidden: onSearchBlur,
  });

  useEffect(() => {
    if (options.length !== previousOptionsLengthRef.current) {
      previousOptionsLengthRef.current = options.length;
      loadMoreRequestLockedRef.current = false;
    }
  }, [options.length]);

  useEffect(() => {
    if (loadingMore) {
      wasLoadingMoreRef.current = true;
      return;
    }
    if (wasLoadingMoreRef.current) {
      wasLoadingMoreRef.current = false;
      loadMoreRequestLockedRef.current = false;
    }
  }, [loadingMore]);

  useEffect(() => {
    loadMoreArmedRef.current = true;
    loadMoreRequestLockedRef.current = false;
  }, [listOpen, query]);

  useEffect(() => {
    if (!listOpen || !onSearchBlur) return undefined;

    function clearPointerResetTimer() {
      if (pointerResetTimerRef.current !== null) {
        window.clearTimeout(pointerResetTimerRef.current);
        pointerResetTimerRef.current = null;
      }
    }

    function handlePointerDown(event: PointerEvent) {
      const target = event.target as Node;
      if (rootRef.current?.contains(target) || listRef.current?.contains(target)) {
        clearPointerResetTimer();
        pointerInsideRef.current = true;
        return;
      }
      clearPointerResetTimer();
      pointerInsideRef.current = false;
      dismissedByPointerRef.current = true;
      onSearchBlur?.();
    }

    function handlePointerEnd() {
      if (!pointerInsideRef.current) return;
      clearPointerResetTimer();
      pointerResetTimerRef.current = window.setTimeout(() => {
        pointerInsideRef.current = false;
        pointerResetTimerRef.current = null;
      }, 0);
    }

    function handleKeyDown(event: globalThis.KeyboardEvent) {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      onSearchBlur?.();
    }

    document.addEventListener('pointerdown', handlePointerDown);
    document.addEventListener('pointerup', handlePointerEnd);
    document.addEventListener('pointercancel', handlePointerEnd);
    document.addEventListener('keydown', handleKeyDown, true);
    return () => {
      clearPointerResetTimer();
      pointerInsideRef.current = false;
      document.removeEventListener('pointerdown', handlePointerDown);
      document.removeEventListener('pointerup', handlePointerEnd);
      document.removeEventListener('pointercancel', handlePointerEnd);
      document.removeEventListener('keydown', handleKeyDown, true);
    };
  }, [listOpen, onSearchBlur]);

  function getOptionClassName(option: SearchableResourceOption<T>) {
    const selected = option.id === value;
    const customClassName = typeof optionClassName === 'function' ? optionClassName(option, selected) : optionClassName;
    return customClassName;
  }

  function handleListScroll(event: UIEvent<HTMLDivElement>) {
    const list = event.currentTarget;
    const distanceToBottom = list.scrollHeight - list.scrollTop - list.clientHeight;
    if (distanceToBottom > 48) {
      loadMoreArmedRef.current = true;
      return;
    }
    if (!hasMore || loadingMore || !onLoadMore || !loadMoreArmedRef.current || loadMoreRequestLockedRef.current) return;
    loadMoreArmedRef.current = false;
    loadMoreRequestLockedRef.current = true;
    onLoadMore();
  }

  function handleLoadMoreClick() {
    if (!hasMore || loadingMore || !onLoadMore || loadMoreRequestLockedRef.current) return;
    loadMoreRequestLockedRef.current = true;
    onLoadMore();
  }

  function handleSearchBlur(event: FocusEvent<HTMLDivElement>) {
    const nextFocusedElement = event.relatedTarget;
    if (
      nextFocusedElement instanceof Node
      && (rootRef.current?.contains(nextFocusedElement) || listRef.current?.contains(nextFocusedElement))
    ) {
      return;
    }
    if (pointerInsideRef.current) {
      return;
    }
    if (dismissedByPointerRef.current) {
      dismissedByPointerRef.current = false;
      return;
    }
    onSearchBlur?.();
  }

  const listNode = listOpen && !inlineLoadingOnly ? (
    <div
      ref={listRef}
      className={[
        'ui-searchable-resource-select-list',
        effectivePresentation === 'popover' ? 'is-popover is-portaled' : 'is-inline',
        listClassName,
      ].filter(Boolean).join(' ')}
      data-placement={effectivePresentation === 'popover' ? popoverPlacement : undefined}
      style={effectivePresentation === 'popover' ? popoverStyle : undefined}
      role="listbox"
      aria-label={`${ariaLabel}结果`}
      onMouseDown={(event) => {
        // Keep input focused when clicking list buttons on WebKit/Firefox
        // without blocking native scrollbar dragging on the listbox container itself.
        if (event.target !== event.currentTarget) {
          event.preventDefault();
        }
      }}
      onScroll={handleListScroll}
      onBlur={effectivePresentation === 'popover' && onSearchBlur ? handleSearchBlur : undefined}
    >
      {options.length === 0 ? (
        loading ? (
          <p className="ui-searchable-resource-select-empty" role="status">正在加载选项…</p>
        ) : (
          <p className="ui-searchable-resource-select-empty">{emptyText}</p>
        )
      ) : null}
      {options.map((option) => {
        const selected = option.id === value;
        return (
          <button
            key={option.id}
            type="button"
            role="option"
            aria-selected={selected}
            disabled={disabled || option.disabled}
            className={getOptionClassName(option)}
            onClick={() => onChange(option.id)}
          >
            {option.image ? (
              <span className="ui-searchable-resource-select-option-media" aria-hidden="true">
                {option.image}
              </span>
            ) : null}
            <span className="ui-searchable-resource-select-option-copy">
              <strong>{option.label}</strong>
              {option.description ? <small>{option.description}</small> : null}
            </span>
          </button>
        );
      })}
      {options.length > 0 && (hasMore || loadingMore) ? (
        <div className="ui-searchable-resource-select-more">
          {loadingMore ? (
            <span role="status">{loadingMoreText}</span>
          ) : (
            <button type="button" onClick={handleLoadMoreClick} disabled={disabled || !onLoadMore}>
              {loadMoreText}
            </button>
          )}
        </div>
      ) : null}
    </div>
  ) : null;

  return (
    <div
      className={['ui-searchable-resource-select', className].filter(Boolean).join(' ')}
      ref={rootRef}
      onBlur={onSearchBlur ? handleSearchBlur : undefined}
      onFocusCapture={onSearchBlur ? () => {
        dismissedByPointerRef.current = false;
      } : undefined}
    >
      {showSearch ? (
        <SearchField
          className={searchClassName}
          inputId={searchInputId}
          inputClassName={searchInputClassName}
          inputRef={searchInputRef}
          ariaLabel={ariaLabel}
          placeholder={placeholder}
          value={query}
          loading={loading && !inlineLoadingOnly}
          disabled={disabled}
          showClear={showClear}
          leadingIcon={leadingIcon}
          onChange={onQueryChange}
          onClear={onSearchClear}
          onCompositionStart={onSearchCompositionStart}
          onCompositionEnd={onSearchCompositionEnd}
          onKeyDown={onSearchKeyDown}
          onFocus={onSearchFocus}
          onClick={onSearchClick}
        />
      ) : null}
      {listOpen && inlineLoadingOnly ? (
        <p className="ui-searchable-resource-select-loading" role="status">正在加载选项…</p>
      ) : null}
      {effectivePresentation === 'popover' && listNode && typeof document !== 'undefined'
        ? createPortal(listNode, document.body)
        : listNode}
    </div>
  );
}
