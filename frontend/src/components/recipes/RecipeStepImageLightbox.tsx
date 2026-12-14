import { useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import type { RecipeStepImage } from '../../api/types/recipe';
import { resolveMediaUrl } from '../../lib/assets';

export function RecipeStepImageLightbox(props: {
  images: readonly RecipeStepImage[];
  activeIndex: number;
  stepTitle?: string;
  onChangeIndex: (index: number) => void;
  onClose: () => void;
}) {
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const total = props.images.length;
  const safeIndex = Math.max(0, Math.min(props.activeIndex, Math.max(total - 1, 0)));
  const current = props.images[safeIndex];

  useEffect(() => {
    const previousActive = document.activeElement as HTMLElement | null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    closeButtonRef.current?.focus();

    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        event.preventDefault();
        props.onClose();
      } else if (event.key === 'ArrowLeft' && total > 1) {
        event.preventDefault();
        props.onChangeIndex((safeIndex - 1 + total) % total);
      } else if (event.key === 'ArrowRight' && total > 1) {
        event.preventDefault();
        props.onChangeIndex((safeIndex + 1) % total);
      }
    }

    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
      document.body.style.overflow = previousOverflow;
      previousActive?.focus?.();
    };
  }, [props, safeIndex, total]);

  if (!current) return null;

  const largeUrl =
    resolveMediaUrl(current.image, 'large') ??
    resolveMediaUrl(current.image, 'card') ??
    resolveMediaUrl(current.image, 'original');
  const altText = current.caption || props.stepTitle || `步骤参考图 ${safeIndex + 1}`;

  const content = (
    <div
      className="recipe-step-lightbox-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={props.stepTitle ? `${props.stepTitle} 步骤参考图` : '步骤参考图预览'}
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          props.onClose();
        }
      }}
    >
      <div className="recipe-step-lightbox-frame">
        <div className="recipe-step-lightbox-header">
          <div className="recipe-step-lightbox-title-group">
            {props.stepTitle ? <strong className="recipe-step-lightbox-title">{props.stepTitle}</strong> : null}
            {total > 1 ? (
              <span className="recipe-step-lightbox-counter">
                {safeIndex + 1} / {total}
              </span>
            ) : null}
          </div>
          <button
            ref={closeButtonRef}
            type="button"
            className="recipe-step-lightbox-close"
            onClick={props.onClose}
            aria-label="关闭参考图预览"
          >
            <svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
              <path
                d="M5 5l10 10M15 5L5 15"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.9"
                strokeLinecap="round"
              />
            </svg>
          </button>
        </div>

        <div className="recipe-step-lightbox-stage">
          {total > 1 ? (
            <button
              type="button"
              className="recipe-step-lightbox-nav is-prev"
              onClick={() => props.onChangeIndex((safeIndex - 1 + total) % total)}
              aria-label="上一张参考图"
            >
              <svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
                <path
                  d="M12.5 4.5 7 10l5.5 5.5"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              </svg>
            </button>
          ) : null}

          <img
            src={largeUrl}
            alt={altText}
            className="recipe-step-lightbox-image"
          />

          {total > 1 ? (
            <button
              type="button"
              className="recipe-step-lightbox-nav is-next"
              onClick={() => props.onChangeIndex((safeIndex + 1) % total)}
              aria-label="下一张参考图"
            >
              <svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
                <path
                  d="M7.5 4.5 13 10l-5.5 5.5"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              </svg>
            </button>
          ) : null}
        </div>

        {current.caption ? (
          <p className="recipe-step-lightbox-caption">{current.caption}</p>
        ) : null}
      </div>
    </div>
  );

  return typeof document !== 'undefined' ? createPortal(content, document.body) : content;
}
