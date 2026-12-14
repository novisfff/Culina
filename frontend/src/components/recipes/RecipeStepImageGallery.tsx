import { useState } from 'react';
import type { RecipeStepImage } from '../../api/types/recipe';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { RecipeStepImageLightbox } from './RecipeStepImageLightbox';

export function RecipeStepImageGallery(props: {
  images?: readonly RecipeStepImage[] | null;
  variant: 'cook' | 'detail' | 'preview';
  stepTitle?: string;
}) {
  const [lightboxIndex, setLightboxIndex] = useState<number | null>(null);
  const images = (props.images ?? []).filter((item) => Boolean(item?.media_id && item?.image));

  if (images.length === 0) {
    return null;
  }

  return (
    <>
      <div
        className={`recipe-step-gallery is-${props.variant}`}
        data-image-count={images.length}
        aria-label={props.stepTitle ? `${props.stepTitle} 步骤参考图` : '步骤参考图'}
      >
        {images.map((item, index) => {
          const preferredSize = props.variant === 'detail' ? 'thumb' : 'card';
          const src =
            resolveMediaUrl(item.image, preferredSize) ??
            resolveMediaUrl(item.image, 'card') ??
            resolveMediaUrl(item.image, 'original');
          const srcSet = buildMediaSrcSet(item.image);
          const sizes = buildMediaSizes(props.variant === 'detail' ? 'thumb' : 'card');
          const alt = item.caption || `${props.stepTitle || '步骤'}参考图 ${index + 1}`;
          return (
            <button
              key={`${item.media_id}-${index}`}
              type="button"
              className={`recipe-step-gallery-item${item.caption ? ' has-caption' : ''}`}
              onClick={() => setLightboxIndex(index)}
              aria-label={item.caption ? `放大查看参考图：${item.caption}` : `放大查看第 ${index + 1} 张参考图`}
            >
              <span className="recipe-step-gallery-media">
                <MediaWithPlaceholder
                  src={src}
                  srcSet={srcSet}
                  sizes={sizes}
                  alt={alt}
                  loading="lazy"
                  decoding="async"
                  showLabel={false}
                />
                <span className="recipe-step-gallery-zoom-badge" aria-hidden="true">
                  查看大图
                </span>
              </span>
              {props.variant !== 'detail' && item.caption ? (
                <span className="recipe-step-gallery-caption">{item.caption}</span>
              ) : null}
            </button>
          );
        })}
      </div>

      {lightboxIndex !== null ? (
        <RecipeStepImageLightbox
          images={images}
          activeIndex={lightboxIndex}
          stepTitle={props.stepTitle}
          onChangeIndex={setLightboxIndex}
          onClose={() => setLightboxIndex(null)}
        />
      ) : null}
    </>
  );
}
