import { useEffect, useId, useRef } from 'react';
import type { RecipeStepImage } from '../../api/types/recipe';
import { resolveMediaUrl } from '../../lib/assets';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { WorkspaceOverlayFrame } from '../ui-kit';

export function RecipeStepImageLightbox(props: {
  images: readonly RecipeStepImage[];
  activeIndex: number;
  stepTitle?: string;
  onChangeIndex: (index: number) => void;
  onClose: () => void;
}) {
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const titleId = useId();
  const total = props.images.length;
  const safeIndex = Math.max(0, Math.min(props.activeIndex, Math.max(total - 1, 0)));
  const current = props.images[safeIndex];

  // Keep latest index/callback in refs so timer ticks or switching images never
  // re-run the overlay mount lifecycle or steal keyboard focus back to close.
  const navStateRef = useRef({ safeIndex, total, onChangeIndex: props.onChangeIndex });
  navStateRef.current = { safeIndex, total, onChangeIndex: props.onChangeIndex };

  useEffect(() => {
    if (total <= 1) return undefined;
    function handleArrowKey(event: KeyboardEvent) {
      const { safeIndex: idx, total: count, onChangeIndex } = navStateRef.current;
      if (count <= 1) return;
      if (event.key === 'ArrowLeft') {
        event.preventDefault();
        onChangeIndex((idx - 1 + count) % count);
      } else if (event.key === 'ArrowRight') {
        event.preventDefault();
        onChangeIndex((idx + 1) % count);
      }
    }
    window.addEventListener('keydown', handleArrowKey);
    return () => window.removeEventListener('keydown', handleArrowKey);
  }, [total]);

  if (!current) return null;

  const largeUrl =
    resolveMediaUrl(current.image, 'large') ??
    resolveMediaUrl(current.image, 'card') ??
    resolveMediaUrl(current.image, 'original');
  const altText = current.caption || props.stepTitle || `步骤参考图 ${safeIndex + 1}`;
  const headingText = props.stepTitle ? `${props.stepTitle} · 步骤参考图` : '步骤参考图预览';

  return (
    <WorkspaceOverlayFrame
      portal
      labelledBy={titleId}
      initialFocusRef={closeButtonRef}
      rootClassName="recipe-step-lightbox-root"
      onClose={props.onClose}
    >
      <div
        className="recipe-step-lightbox-frame workspace-overlay-panel"
        data-workspace-overlay-panel="true"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <div className="recipe-step-lightbox-header">
          <div className="recipe-step-lightbox-title-group">
            <strong id={titleId} className="recipe-step-lightbox-title">
              {headingText}
            </strong>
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

          <MediaWithPlaceholder
            src={largeUrl}
            alt={altText}
            loading="eager"
            className="recipe-step-lightbox-media"
            imageClassName="recipe-step-lightbox-image"
            loadingLabel="正在加载参考图…"
            errorLabel="参考图加载失败"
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
    </WorkspaceOverlayFrame>
  );
}
