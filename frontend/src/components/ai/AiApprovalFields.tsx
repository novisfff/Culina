import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { ComboboxField, DropdownSelect } from '../ui-kit';
import type { DropdownSelectOption, SearchableResourceOption } from '../ui-kit';
import { buildUnitPresetOptions } from '../ingredients/ingredientWorkspaceForms';
import { asNumber, asText, draftNumberFromInput, draftNumberInputValue } from './aiDraftValueUtils';
import { AiDraftField } from './draft-ui/AiDraftField';
import { AiDraftResourceField } from './draft-ui/AiDraftResourceField';

function textFromUnknownItem(value: unknown) {
  if (typeof value === 'string') return value;
  if (typeof value === 'number') return String(value);
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return '';
  const record = value as Record<string, unknown>;
  return asText(record.name) || asText(record.title) || asText(record.label) || asText(record.ingredient_name) || asText(record.ingredientName);
}

function normalizeSearchText(value: string) {
  return value.trim().toLowerCase();
}

export type AiResourceKind = 'food' | 'ingredient';

export type AiResourceOption = {
  id: string;
  label: string;
  description?: string;
  imageUrl?: string;
  unit?: string;
  quantityTrackingMode?: 'track_quantity' | 'not_track_quantity';
  foodType?: string;
  stockQuantity?: number | null;
};

export type AiResourceOptionLoader = (
  kind: AiResourceKind,
  params: { query: string; offset: number; limit: number },
) => Promise<AiResourceOption[]>;

type MealPlanIngredientItem = {
  ingredientId: string;
  name: string;
  quantity: number | '';
  unit: string;
};

function unitPresetOptions(value: string) {
  return buildUnitPresetOptions(value).map((unit) => ({ value: unit, label: unit }));
}

function isPublicAssetImage(url?: string): url is string {
  return Boolean(url?.startsWith('/assets/'));
}

function ResourceThumbnail({ option }: { option?: AiResourceOption | null }) {
  const imageUrl = option?.imageUrl;
  if (isPublicAssetImage(imageUrl)) {
    return (
      <span className="ai-resource-thumbnail-frame">
        <img className="ai-resource-thumbnail" src={imageUrl} alt="" />
      </span>
    );
  }
  return (
    <MediaWithPlaceholder
      className="ai-resource-thumbnail-frame"
      imageClassName="ai-resource-thumbnail"
      src={imageUrl}
      alt=""
    />
  );
}

export function ResourceSelectIcon({ kind }: { kind?: 'calendar' | 'meal' | 'difficulty' | 'type' | 'step' | 'none' }) {
  if (!kind || kind === 'none') return null;
  if (kind === 'calendar') {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <rect x="4.5" y="5.5" width="15" height="14" rx="3" />
        <path d="M8 3.8v3.4M16 3.8v3.4M4.8 10h14.4" />
      </svg>
    );
  }
  if (kind === 'meal') {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M7 4v16M4.8 4v5.2A2.2 2.2 0 0 0 7 11.4a2.2 2.2 0 0 0 2.2-2.2V4" />
        <path d="M15.2 4.5c2.4.8 3.8 2.7 3.8 5.4 0 2.2-1 4-2.7 4.9V20" />
      </svg>
    );
  }
  if (kind === 'difficulty') {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M5 18.5V14M12 18.5V9M19 18.5V4.5" />
      </svg>
    );
  }
  if (kind === 'type') {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M5 6.5h14M5 12h14M5 17.5h9" />
      </svg>
    );
  }
  if (kind === 'step') {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M7 5.5h12M7 12h12M7 18.5h12" />
        <circle cx="4" cy="5.5" r="1" fill="currentColor" />
        <circle cx="4" cy="12" r="1" fill="currentColor" />
        <circle cx="4" cy="18.5" r="1" fill="currentColor" />
      </svg>
    );
  }
  return null;
}

export function ApprovalSelectField({
  label,
  value,
  disabled,
  options,
  icon,
  useSelectedOptionIcon = false,
  className = '',
  onChange,
}: {
  label: string;
  value: string;
  disabled: boolean;
  options: readonly DropdownSelectOption<string>[];
  icon?: 'calendar' | 'meal' | 'difficulty' | 'type' | 'step' | 'none';
  useSelectedOptionIcon?: boolean;
  className?: string;
  onChange: (value: string) => void;
}) {
  const selectedOptionIcon = useSelectedOptionIcon
    ? options.find((option) => option.value === value)?.icon
    : undefined;
  const leadingIcon = selectedOptionIcon
    ?? (icon && icon !== 'none' ? <ResourceSelectIcon kind={icon} /> : undefined);
  return (
    <AiDraftField label={label} className={`ai-resource-field ai-resource-field-choice ${className}`.trim()}>
      <DropdownSelect
        ariaLabel={label}
        placeholder="请选择"
        value={value}
        options={options}
        disabled={disabled}
        className="ai-choice-select"
        triggerClassName="ai-single-select-trigger"
        menuClassName="ai-resource-menu ai-single-select-menu"
        leadingIcon={leadingIcon}
        onChange={(nextValue) => onChange(nextValue)}
      />
    </AiDraftField>
  );
}

export function ApprovalComboboxField({
  label,
  value,
  disabled,
  options,
  placeholder,
  icon,
  allowCustom = true,
  className = '',
  onChange,
}: {
  label: string;
  value: string;
  disabled: boolean;
  options: Array<{ value: string; label: string; description?: string }>;
  placeholder?: string;
  icon?: 'calendar' | 'meal' | 'difficulty' | 'type' | 'step' | 'none';
  allowCustom?: boolean;
  className?: string;
  onChange: (value: string) => void;
}) {
  const leadingIcon = icon && icon !== 'none' ? <ResourceSelectIcon kind={icon} /> : undefined;
  return (
    <AiDraftField label={label} className={`ai-resource-field ai-resource-field-choice ai-resource-field-combobox ${className}`.trim()}>
      <ComboboxField
        ariaLabel={label}
        placeholder={placeholder ?? '请选择或输入'}
        value={value}
        options={options}
        disabled={disabled}
        allowCustom={allowCustom}
        className="ai-resource-select ai-combobox-select ai-choice-combobox"
        menuClassName="ai-resource-menu ai-combobox-menu"
        customOptionClassName="ai-combobox-custom-option"
        leadingIcon={leadingIcon}
        onChange={(nextValue) => onChange(String(nextValue))}
      />
    </AiDraftField>
  );
}

export function ApprovalMultiSelectField({
  label,
  values,
  disabled,
  options,
  onChange,
}: {
  label: string;
  values: string[];
  disabled: boolean;
  options: Array<{ value: string; label: string }>;
  onChange: (values: string[]) => void;
}) {
  const [isOpen, setIsOpen] = useState(false);
  const selectedLabels = options.filter((option) => values.includes(option.value)).map((option) => option.label);
  return (
    <AiDraftField label={label} className="ai-resource-field ai-resource-field-multi">
      <div className={`ai-resource-select ai-choice-select${isOpen ? ' is-open' : ''}${disabled ? ' is-disabled' : ''}`}>
        <ResourceSelectIcon kind="meal" />
        <button
          className="ai-multi-select-trigger"
          type="button"
          disabled={disabled}
          aria-expanded={isOpen}
          onBlur={() => window.setTimeout(() => setIsOpen(false), 120)}
          onClick={() => setIsOpen((current) => !current)}
          onKeyDown={(event) => {
            if (event.key === 'Escape') setIsOpen(false);
          }}
        >
          {selectedLabels.length > 0 ? selectedLabels.join('、') : '请选择'}
        </button>
        <span className="ai-resource-select-chevron" aria-hidden="true" />
        {!disabled && isOpen && (
          <div className="ai-resource-menu ai-choice-menu" role="listbox" aria-multiselectable="true">
            {options.map((option) => {
              const selected = values.includes(option.value);
              return (
                <button
                  key={option.value}
                  type="button"
                  className={selected ? 'is-selected' : ''}
                  aria-selected={selected}
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => onChange(selected ? values.filter((value) => value !== option.value) : [...values, option.value])}
                >
                  <span className="ai-choice-check" aria-hidden="true">{selected ? '✓' : ''}</span>
                  <strong>{option.label}</strong>
                </button>
              );
            })}
          </div>
        )}
      </div>
    </AiDraftField>
  );
}

export function AiSearchableResourceSelect({
  kind,
  label,
  value,
  selectedLabel,
  placeholder,
  disabled,
  selectedOption,
  loadOptions,
  excludeIds = [],
  onSelect,
}: {
  kind: AiResourceKind;
  label: string;
  value: string;
  selectedLabel?: string;
  placeholder: string;
  disabled: boolean;
  selectedOption?: AiResourceOption | null;
  loadOptions: AiResourceOptionLoader;
  excludeIds?: string[];
  onSelect: (option: AiResourceOption) => void;
}) {
  const pageSize = 6;
  const [query, setQuery] = useState('');
  const [isOpen, setIsOpen] = useState(false);
  const [loadedOptions, setLoadedOptions] = useState<AiResourceOption[]>([]);
  const [hydratedSelectedOption, setHydratedSelectedOption] = useState<AiResourceOption | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [hasMore, setHasMore] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const requestVersionRef = useRef(0);
  const selectedFromProps = selectedOption && (selectedOption.id === value || (!value && selectedOption.label === selectedLabel))
    ? selectedOption
    : null;
  const selected = selectedFromProps
    ?? (hydratedSelectedOption?.id === value ? hydratedSelectedOption : null);
  const excludedIdSet = useMemo(() => new Set(excludeIds), [excludeIds]);
  const visibleOptions = loadedOptions.filter((option) => !excludedIdSet.has(option.id) || option.id === value);
  const resourceOptions: SearchableResourceOption<string>[] = visibleOptions.map((option) => ({
    id: option.id,
    label: option.label,
    description: option.description,
    image: <ResourceThumbnail option={option} />,
  }));

  const loadPage = useCallback(async (reset: boolean) => {
    if (disabled || (!reset && (isLoading || !hasMore))) return;
    const version = reset ? requestVersionRef.current + 1 : requestVersionRef.current;
    if (reset) requestVersionRef.current = version;
    const offset = reset ? 0 : loadedOptions.length;
    setIsLoading(true);
    setLoadError(false);
    try {
      const nextOptions = await loadOptions(kind, { query: normalizeSearchText(query), offset, limit: pageSize });
      if (version !== requestVersionRef.current) return;
      setLoadedOptions((current) => {
        const base = reset ? [] : current;
        const merged = new Map(base.map((option) => [option.id, option]));
        nextOptions.forEach((option) => merged.set(option.id, option));
        return Array.from(merged.values());
      });
      setHasMore(nextOptions.length === pageSize);
    } catch {
      if (version === requestVersionRef.current) {
        setLoadError(true);
        setHasMore(false);
      }
    } finally {
      if (version === requestVersionRef.current) setIsLoading(false);
    }
  }, [disabled, hasMore, isLoading, kind, loadOptions, loadedOptions.length, query]);

  useEffect(() => {
    if (!value || selectedFromProps || !selectedLabel?.trim()) {
      setHydratedSelectedOption(null);
      return undefined;
    }

    let cancelled = false;
    setHydratedSelectedOption(null);
    void loadOptions(kind, {
      query: normalizeSearchText(selectedLabel),
      offset: 0,
      limit: pageSize,
    }).then((options) => {
      if (cancelled) return;
      setHydratedSelectedOption(options.find((option) => option.id === value) ?? null);
    }).catch(() => {
      if (!cancelled) setHydratedSelectedOption(null);
    });

    return () => {
      cancelled = true;
    };
  }, [kind, loadOptions, selectedFromProps, selectedLabel, value]);

  useEffect(() => {
    if (!isOpen) {
      setQuery('');
      setLoadedOptions([]);
      setHasMore(true);
      setLoadError(false);
      requestVersionRef.current += 1;
      return undefined;
    }
    const timer = window.setTimeout(() => {
      void loadPage(true);
    }, query ? 220 : 0);
    return () => window.clearTimeout(timer);
  }, [isOpen, query]);

  return (
    <AiDraftResourceField
      label={label}
      value={value}
      selectedLabel={selected?.label ?? selectedLabel}
      query={query}
      options={resourceOptions}
      loading={isLoading && loadedOptions.length === 0}
      loadingMore={isLoading && loadedOptions.length > 0}
      hasMore={hasMore}
      disabled={disabled}
      emptyText={loadError ? '加载失败，请关闭后重试' : '没有匹配项'}
      placeholder={placeholder}
      listOpen={!disabled && isOpen}
      leadingIcon={selected ? <ResourceThumbnail option={selected} /> : null}
      className={`ai-resource-field ai-resource-field-${kind}`}
      onQueryChange={(nextQuery) => {
        setQuery(nextQuery);
        setIsOpen(true);
      }}
      onChange={(nextId) => {
        const option = visibleOptions.find((item) => item.id === nextId);
        if (!option) return;
        onSelect(option);
        setIsOpen(false);
      }}
      onLoadMore={() => void loadPage(false)}
      onSearchFocus={() => setIsOpen(true)}
      onSearchBlur={() => setIsOpen(false)}
      onSearchClear={() => {
        setQuery('');
        setIsOpen(true);
      }}
      onSearchKeyDown={(event) => {
        if (event.key !== 'Escape' || !isOpen) return;
        event.preventDefault();
        event.stopPropagation();
        setIsOpen(false);
      }}
    />
  );
}

export function normalizeMealPlanIngredientItems(value: unknown, options: AiResourceOption[]): MealPlanIngredientItem[] {
  const rawItems = Array.isArray(value) ? value : [];
  return rawItems.flatMap((value): MealPlanIngredientItem[] => {
    const record = typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : null;
    const name = typeof value === 'string' ? value : record ? textFromUnknownItem(record) : '';
    if (!name) return [];
    const ingredientId = record ? asText(record.ingredientId) || asText(record.ingredient_id) || asText(record.id) : '';
    const option = options.find((item) => item.id === ingredientId) ?? options.find((item) => item.label === name);
    return [{
      ingredientId: option?.id ?? ingredientId,
      name: option?.label ?? name,
      quantity: draftNumberInputValue(record?.quantity, 1),
      unit: asText(record?.unit) || option?.unit || '份',
    }];
  });
}

function UnitComboboxInput({
  value,
  disabled,
  ariaLabel,
  onChange,
}: {
  value: string;
  disabled: boolean;
  ariaLabel: string;
  onChange: (value: string) => void;
}) {
  const [isOpen, setIsOpen] = useState(false);
  const [query, setQuery] = useState('');
  const closeTimerRef = useRef<number | null>(null);
  const options = useMemo(() => unitPresetOptions(''), []);
  const normalizedQuery = normalizeSearchText(query);
  const normalizedValue = normalizeSearchText(value);
  const visibleOptions = options.filter((option) => {
    if (!normalizedQuery) return true;
    return normalizeSearchText(`${option.label} ${option.value}`).includes(normalizedQuery);
  });
  const exactMatch = options.some((option) => normalizeSearchText(option.value) === normalizedValue);
  const customValue = value.trim();
  const showCustom = customValue && !exactMatch;
  const openMenu = () => {
    if (closeTimerRef.current) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
    setQuery('');
    setIsOpen(true);
  };
  const closeMenuSoon = () => {
    closeTimerRef.current = window.setTimeout(() => setIsOpen(false), 120);
  };
  const selectValue = (nextValue: string) => {
    onChange(nextValue);
    setQuery('');
    setIsOpen(false);
  };

  useEffect(() => () => {
    if (closeTimerRef.current) window.clearTimeout(closeTimerRef.current);
  }, []);

  return (
    <div className={`ai-ingredient-unit-combobox${isOpen ? ' is-open' : ''}`}>
      <input
        type="text"
        value={value}
        disabled={disabled}
        aria-label={ariaLabel}
        role="combobox"
        aria-expanded={isOpen}
        onFocus={openMenu}
        onBlur={closeMenuSoon}
        onChange={(event) => {
          if (closeTimerRef.current) {
            window.clearTimeout(closeTimerRef.current);
            closeTimerRef.current = null;
          }
          setQuery(event.target.value);
          onChange(event.target.value);
          setIsOpen(true);
        }}
      />
      <span className="ai-ingredient-unit-chevron" aria-hidden="true" />
      {!disabled && isOpen && (
        <div className="ai-resource-menu ai-combobox-menu ai-ingredient-unit-menu" role="listbox" onMouseDown={(event) => event.preventDefault()}>
          {visibleOptions.map((option) => {
            const selected = option.value === value;
            return (
              <button
                key={option.value}
                type="button"
                className={selected ? 'is-selected' : ''}
                role="option"
                aria-selected={selected}
                onClick={() => selectValue(option.value)}
              >
                <span className="ai-combobox-option-mark" aria-hidden="true" />
                <span>
                  <strong>{option.label}</strong>
                </span>
              </button>
            );
          })}
          {showCustom && (
            <button
              type="button"
              className="ai-combobox-custom-option"
              role="option"
              aria-selected="false"
              onClick={() => selectValue(customValue)}
            >
              <span className="ai-combobox-option-mark is-custom" aria-hidden="true">＋</span>
              <span>
                <strong>使用自定义：{customValue}</strong>
              </span>
            </button>
          )}
          {visibleOptions.length === 0 && !showCustom && (
            <p className="ai-resource-menu-state">没有匹配项</p>
          )}
        </div>
      )}
    </div>
  );
}

export function IngredientQuantityPicker({
  label,
  items,
  disabled,
  selectedOptions,
  loadOptions,
  onChange,
}: {
  label: string;
  items: MealPlanIngredientItem[];
  disabled: boolean;
  selectedOptions: AiResourceOption[];
  loadOptions: AiResourceOptionLoader;
  onChange: (items: MealPlanIngredientItem[]) => void;
}) {
  const selectedIds = new Set(items.map((item) => item.ingredientId).filter(Boolean));
  const updateItem = (index: number, patch: Partial<MealPlanIngredientItem>) => {
    onChange(items.map((item, itemIndex) => itemIndex === index ? { ...item, ...patch } : item));
  };

  return (
    <section className="ai-meal-plan-ingredients">
      <div className="ai-meal-plan-ingredients-head">
        <span>{label}</span>
        <small>{items.length > 0 ? `${items.length} 种` : '选填'}</small>
      </div>
      <div className="ai-meal-plan-ingredient-list">
        {items.map((item, index) => (
          <div className="ai-meal-plan-ingredient-row" key={`${item.ingredientId || item.name}-${index}`}>
            <AiSearchableResourceSelect
              kind="ingredient"
              label={`食材 ${index + 1}`}
              value={item.ingredientId}
              selectedLabel={item.name}
              placeholder="搜索食材"
              disabled={disabled}
              selectedOption={selectedOptions.find((option) => option.id === item.ingredientId) ?? null}
              loadOptions={loadOptions}
              onSelect={(option) => updateItem(index, { ingredientId: option.id, name: option.label, unit: option.unit || item.unit || '份' })}
            />
            <div className="ai-meal-plan-ingredient-actions">
              <label className="ai-resource-field ai-ingredient-quantity-field">
                <span>数量</span>
                <div className="ai-ingredient-quantity-control">
                  <input
                    type="number"
                    min={0.1}
                    step={0.1}
                    value={draftNumberInputValue(item.quantity, 1)}
                    disabled={disabled}
                    aria-label={`${item.name}数量`}
                    onChange={(event) => updateItem(index, { quantity: draftNumberFromInput(event.target.value) })}
                  />
                  <UnitComboboxInput
                    value={item.unit}
                    disabled={disabled}
                    ariaLabel={`${item.name}单位`}
                    onChange={(unit) => updateItem(index, { unit })}
                  />
                </div>
              </label>
              {!disabled && (
                <button className="ai-ingredient-remove-button" type="button" aria-label={`移除${item.name}`} onClick={() => onChange(items.filter((_, itemIndex) => itemIndex !== index))}>
                  移除
                </button>
              )}
            </div>
          </div>
        ))}
      </div>
      {!disabled && (
        <AiSearchableResourceSelect
          kind="ingredient"
          label={items.length > 0 ? '添加食材' : '选择食材'}
          value=""
          placeholder="搜索食材库"
          disabled={false}
          selectedOption={null}
          loadOptions={loadOptions}
          excludeIds={Array.from(selectedIds)}
          onSelect={(option) => onChange([...items, { ingredientId: option.id, name: option.label, quantity: 1, unit: option.unit || '份' }])}
        />
      )}
    </section>
  );
}
