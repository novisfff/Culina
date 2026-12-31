import { useState, type CompositionEvent, type ReactNode } from 'react';
import type { Food, MealType } from '../../api/types/food';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { SearchableResourceSelect } from '../ui-kit';

export type FoodPlanDateOption = {
  value: string;
  label: string;
  display: string;
};

export type FoodPlanMealOption = {
  value: MealType;
  label: string;
};

export function FoodPlanSelectedHero(props: {
  food: Food;
  coverUrl?: string;
  coverSrcSet?: string;
  coverSizes?: string;
  typeLabel: string;
  sourceLabel: string;
  capabilityLabel: string;
  iconKind: 'bookOpen' | 'clipboard';
  disabled?: boolean;
  onClear: () => void;
}) {
  return (
    <div className="recipe-plan-dialog-hero">
      <div className="recipe-plan-selected-cover">
        <MediaWithPlaceholder
          src={props.coverUrl}
          srcSet={props.coverSrcSet}
          sizes={props.coverSizes}
          alt={props.food.name}
          showLabel={false}
        />
      </div>
      <div className="recipe-plan-selected-copy">
        <span className="recipe-plan-dialog-kicker">将加入餐食计划</span>
        <strong>{props.food.name}</strong>
        <div className="recipe-plan-selected-meta">
          <span className="recipe-plan-meta-type">{props.typeLabel}</span>
          <span className="recipe-plan-meta-text">
            {[props.sourceLabel, props.capabilityLabel].filter(Boolean).join(' · ')}
          </span>
        </div>
      </div>
      <button className="recipe-plan-change-food" type="button" onClick={props.onClear} disabled={props.disabled}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M4 17v3h3l10-10-3-3L4 17Z" />
          <path d="m14 7 3 3" />
        </svg>
        修改
      </button>
    </div>
  );
}

export function FoodPlanFoodPicker(props: {
  searchInputId: string;
  value: string;
  query: string;
  loading: boolean;
  loadingMore: boolean;
  hasMore: boolean;
  disabled?: boolean;
  options: Array<{ id: string; label: string; description: string; image: ReactNode }>;
  emptyText: string;
  onCompositionStart: (event: CompositionEvent<HTMLInputElement>) => void;
  onCompositionEnd: (event: CompositionEvent<HTMLInputElement>) => void;
  onQueryChange: (value: string) => void;
  onLoadMore: () => void;
  onChange: (foodId: string) => void;
}) {
  const [pickerOpen, setPickerOpen] = useState(false);

  return (
    <div className="recipe-plan-picker">
      <div className="recipe-plan-field-head">
        <label htmlFor={props.searchInputId}>选择食物</label>
        <span className="recipe-plan-field-hint">支持按食物名、来源或类型搜索</span>
      </div>
      <SearchableResourceSelect
        searchInputId={props.searchInputId}
        ariaLabel="选择食物"
        placeholder="点击搜索或选择食物、来源或场景"
        value={props.value}
        query={props.query}
        listOpen={pickerOpen}
        presentation="popover"
        loading={props.loading}
        loadingMore={props.loadingMore}
        hasMore={props.hasMore}
        disabled={props.disabled}
        loadMoreText="加载更多食物"
        loadingMoreText="正在加载更多食物…"
        options={props.options}
        emptyText={props.emptyText}
        onSearchFocus={() => setPickerOpen(true)}
        onSearchClick={() => setPickerOpen(true)}
        onSearchBlur={() => setPickerOpen(false)}
        onSearchCompositionStart={props.onCompositionStart}
        onSearchCompositionEnd={props.onCompositionEnd}
        onQueryChange={(nextQuery) => {
          setPickerOpen(true);
          props.onQueryChange(nextQuery);
        }}
        onLoadMore={props.onLoadMore}
        onChange={(foodId) => {
          setPickerOpen(false);
          props.onChange(foodId);
        }}
      />
    </div>
  );
}

export function FoodPlanDateMealNoteFields(props: {
  planDate: string;
  mealType: MealType;
  note: string;
  todayDate: string;
  planDateOptions: FoodPlanDateOption[];
  mealOptions: FoodPlanMealOption[];
  notePlaceholder: string;
  disabled?: boolean;
  onPlanDateChange: (date: string) => void;
  onMealTypeChange: (mealType: MealType) => void;
  onPlanNoteChange: (note: string) => void;
}) {
  const [hoveredPlanDate, setHoveredPlanDate] = useState<string | null>(null);
  const selectedDateOption = props.planDateOptions.find((date) => date.value === props.planDate);
  const selectedDateHint = selectedDateOption
    ? `${selectedDateOption.value === props.todayDate ? '今天' : selectedDateOption.label} ${selectedDateOption.display}`
    : null;

  return (
    <>
      <div className="recipe-plan-form-row">
        <div className="recipe-plan-date-field recipe-plan-form-field">
          <div className="recipe-plan-field-head">
            <span>计划日期</span>
            {selectedDateHint ? <span className="recipe-plan-field-hint">{selectedDateHint}</span> : null}
          </div>
          <div className="recipe-plan-date-strip food-plan-date-strip" role="radiogroup" aria-label="计划日期">
            {props.planDateOptions.map((date) => {
              const isToday = date.value === props.todayDate;
              const isSelected = props.planDate === date.value;
              return (
                <button
                  key={date.value}
                  type="button"
                  role="radio"
                  data-date={date.value}
                  className={[
                    isSelected ? 'active' : '',
                    isToday ? 'is-today' : '',
                    hoveredPlanDate === date.value ? 'is-hovered' : '',
                  ].filter(Boolean).join(' ')}
                  aria-checked={isSelected}
                  disabled={props.disabled}
                  onPointerEnter={() => setHoveredPlanDate(date.value)}
                  onPointerLeave={() => setHoveredPlanDate((current) => current === date.value ? null : current)}
                  onClick={() => props.onPlanDateChange(date.value)}
                >
                  <span>{isToday ? '今天' : date.label}</span>
                  <strong>{date.display}</strong>
                </button>
              );
            })}
          </div>
        </div>
        <div className="recipe-plan-meal-field recipe-plan-form-field">
          <span>餐次</span>
          <div className="recipe-plan-meal-segment" role="radiogroup" aria-label="餐次">
            {props.mealOptions.map((item) => {
              const isSelected = props.mealType === item.value;
              return (
                <button
                  key={item.value}
                  type="button"
                  role="radio"
                  className={isSelected ? 'active' : ''}
                  aria-checked={isSelected}
                  disabled={props.disabled}
                  onClick={() => props.onMealTypeChange(item.value)}
                >
                  {item.label}
                </button>
              );
            })}
          </div>
        </div>
      </div>
      <label className="recipe-plan-note-field">
        <span>备注（选填）</span>
        <input
          className="text-input"
          value={props.note}
          placeholder={props.notePlaceholder}
          disabled={props.disabled}
          onChange={(event) => props.onPlanNoteChange(event.target.value)}
        />
      </label>
    </>
  );
}
