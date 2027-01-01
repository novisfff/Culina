import type { CSSProperties, PointerEvent } from 'react';

export type StarRatingInputProps = {
  value: string;
  onChange: (value: string) => void;
  ariaLabel?: string;
  clearAriaLabel?: string;
  emptyLabel?: string;
  min?: number;
  showValueLabel?: boolean;
  allowClear?: boolean;
  disabled?: boolean;
  className?: string;
};

function parseRatingValue(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}

function clampRatingValue(value: number) {
  return Math.min(5, Math.max(0, value));
}

export function StarRatingInput(props: StarRatingInputProps) {
  const minRating = props.min ?? 0;
  const showValueLabel = props.showValueLabel ?? true;
  const allowClear = props.allowClear ?? true;
  const rating = clampRatingValue(parseRatingValue(props.value) ?? 0);
  const emptyLabel = props.emptyLabel ?? '未评分';
  const display = rating > 0 ? `${rating.toFixed(1).replace(/\.0$/, '')} 分` : emptyLabel;
  const ariaValueText = rating > 0 ? display : emptyLabel || '暂未打分';
  const ratingFillStyle = {
    '--rating-width': `${(rating / 5) * 100}%`,
  } as CSSProperties;
  const stars = Array.from({ length: 5 }, (_, index) => <span key={index}>★</span>);
  const className = props.className
    ? `ui-star-rating-input ${props.className}`
    : 'ui-star-rating-input';

  function updateRatingFromClientX(element: HTMLDivElement, clientX: number) {
    if (props.disabled) return;
    const rect = element.getBoundingClientRect();
    if (rect.width <= 0) return;
    const ratio = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
    const nextRating = Math.max(Math.max(0.5, minRating), Math.round(ratio * 10) / 2);
    if (nextRating !== rating) {
      props.onChange(String(nextRating));
    }
  }

  function updateRatingFromPointer(event: PointerEvent<HTMLDivElement>) {
    updateRatingFromClientX(event.currentTarget, event.clientX);
  }

  return (
    <div className={className}>
      <div
        className="ui-star-rating-stars"
        role="slider"
        aria-label={props.ariaLabel ?? '评分'}
        aria-valuemin={minRating}
        aria-valuemax={5}
        aria-valuenow={rating > 0 ? rating : minRating}
        aria-valuetext={ariaValueText}
        aria-disabled={props.disabled ? true : undefined}
        tabIndex={props.disabled ? -1 : 0}
        style={ratingFillStyle}
        onPointerDown={(event) => {
          if (props.disabled) return;
          event.preventDefault();
          event.stopPropagation();
          event.currentTarget.setPointerCapture?.(event.pointerId);
          updateRatingFromPointer(event);
        }}
        onPointerMove={(event) => {
          if (!props.disabled && event.buttons === 1) {
            event.preventDefault();
            event.stopPropagation();
            updateRatingFromPointer(event);
          }
        }}
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
        }}
        onKeyDown={(event) => {
          if (props.disabled) return;
          if (event.key === 'ArrowRight' || event.key === 'ArrowUp') {
            event.preventDefault();
            const nextRating = Math.min(5, rating > 0 ? rating + 0.5 : Math.max(0.5, minRating));
            if (nextRating !== rating) {
              props.onChange(String(nextRating));
            }
            return;
          }
          if (event.key === 'ArrowLeft' || event.key === 'ArrowDown') {
            event.preventDefault();
            const nextRating = Math.max(minRating, rating - 0.5);
            if (nextRating > 0) {
              if (nextRating !== rating) {
                props.onChange(String(nextRating));
              }
            } else if (rating > 0) {
              props.onChange('');
            }
            return;
          }
          if (event.key === 'Home') {
            event.preventDefault();
            if (minRating > 0) {
              if (rating !== minRating) {
                props.onChange(String(minRating));
              }
            } else if (rating > 0) {
              props.onChange('');
            }
            return;
          }
          if (event.key === 'End') {
            event.preventDefault();
            if (rating !== 5) {
              props.onChange('5');
            }
          }
        }}
      >
        <div className="ui-star-rating-layer" aria-hidden="true">
          {stars}
        </div>
        <div className="ui-star-rating-layer is-filled" aria-hidden="true">
          {stars}
        </div>
      </div>
      {showValueLabel && display ? (
        <strong className={rating > 0 ? undefined : 'is-empty'}>{display}</strong>
      ) : null}
      {allowClear ? (
        <button
          className={rating > 0 ? 'ui-star-rating-clear' : 'ui-star-rating-clear is-hidden'}
          type="button"
          aria-label={props.clearAriaLabel ?? '清除评分'}
          disabled={props.disabled || rating <= 0}
          aria-hidden={rating <= 0}
          tabIndex={!props.disabled && rating > 0 ? 0 : -1}
          onClick={(event) => {
            event.preventDefault();
            event.stopPropagation();
            if (!props.disabled && rating > 0) {
              props.onChange('');
            }
          }}
        >
          清除
        </button>
      ) : null}
    </div>
  );
}
